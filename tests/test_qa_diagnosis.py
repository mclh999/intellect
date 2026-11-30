"""T5.2 历史引用证据、四类建议、不确定分支与只读事务边界。"""

from contextlib import closing
import json
import sqlite3

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
import pytest

from intellect.db import connect_database, initialize_database
from intellect.qa import QaDiagnosisError, QaDiagnosisService


@pytest.fixture
def database(tmp_path):
    """创建当前版本已变化、历史引用仍指旧版的隔离库。"""
    path = tmp_path / "diagnosis.db"
    initialize_database(path)
    with closing(connect_database(path)) as connection:
        with connection:
            connection.execute("INSERT INTO knowledge DEFAULT VALUES")
            for number in (1, 2):
                connection.execute(
                    "INSERT INTO knowledge_version (knowledge_id,version_no,title,content,content_hash,change_type) "
                    "VALUES (1,?,?,?,?,0)", (number, f"标题{number}", f"版本{number}全文\n条件与例外  ", f"h{number}"),
                )
            connection.execute("UPDATE knowledge SET current_version_id=2,status=1 WHERE id=1")
            connection.execute("INSERT INTO source_document (title,storage_url,content_hash,status) "
                               "VALUES ('旧来源','archive.txt','dh',1)")
            connection.execute("INSERT INTO document_chunk (source_document_id,chunk_index,content,chunk_hash,location_meta) "
                               "VALUES (1,0,'历史原文\n不删条件与例外  ','ch','{\"page\":2}')")
            connection.execute("INSERT INTO qa_record(question,answer,model,feedback_status,feedback_type,feedback_content) "
                               "VALUES ('问题','原回答','model-v1',2,0,'用户反馈')")
            connection.execute("INSERT INTO qa_citation(qa_record_id,knowledge_id,version_id,chunk_id,score,source) "
                               "VALUES (1,1,1,1,0.8,'both')")
        yield connection, path


def snapshot(connection):
    """保存全部事实表和派生表，检验分析过程零业务写入。"""
    names = connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    return {name: connection.execute(f'SELECT * FROM "{name}"').fetchall() for (name,) in names}


def output(kind=None):
    """生成供模型桩使用的严格建议协议，null 表示证据不足。"""
    return json.dumps({"suggested_type": kind, "reason": "仅依据历史引用，尚待核验。", "suggestion": "补证或人工确认\n完整建议  "}, ensure_ascii=False)


def service(connection, reply=None):
    """构造返回固定输出的注入模型，不访问网络或真实模型。"""
    return QaDiagnosisService(connection, RunnableLambda(lambda _: output() if reply is None else reply))


class TestDiagnosisEvidence:
    def test_historical_version_and_original_text(self, database):
        """停用知识和来源仍按旧引用读取全文，不替换当前版本或修改反馈。"""
        connection, _ = database
        before = snapshot(connection)
        evidence = service(connection).load_evidence(1)
        citation, = evidence.citations
        assert evidence.question == "问题" and evidence.answer == "原回答"
        assert evidence.model == "model-v1" and evidence.feedback_type == 0
        assert citation.version_id == 1 and citation.title == "标题1"
        assert citation.content == "版本1全文\n条件与例外  "
        assert citation.original_text == "历史原文\n不删条件与例外  "
        assert citation.location_meta == '{"page":2}'
        assert (citation.document_id, citation.document_title, citation.storage_url) == (1, "旧来源", "archive.txt")
        assert (citation.score, citation.source) == (0.8, "both")
        assert snapshot(connection) == before and not connection.in_transaction

    def test_no_chunk_and_no_citations_are_explicit(self, database):
        """可空切片保持空，不从当前来源拼凑证据；无引用时仍可报告不确定。"""
        connection, _ = database
        with connection:
            connection.execute("UPDATE qa_citation SET chunk_id=NULL")
        citation, = service(connection).load_evidence(1).citations
        assert citation.original_text is None and citation.document_id is None
        with connection:
            connection.execute("DELETE FROM qa_citation")
        result = service(connection).diagnose(1)
        assert result.evidence.citations == () and result.suggested_type is None

    @pytest.mark.parametrize("record", [0, -1, True, "1", 999])
    def test_invalid_or_missing_record(self, database, record):
        """非法 ID 或缺失问答须报错，且不遗留读取事务。"""
        connection, _ = database
        with pytest.raises(QaDiagnosisError):
            service(connection).diagnose(record)
        assert not connection.in_transaction

    def test_cross_knowledge_citation_fails(self, database):
        """SQL 外键不覆盖的跨知识引用必须失败，不把错误正文交给模型。"""
        connection, _ = database
        with connection:
            connection.execute("INSERT INTO knowledge DEFAULT VALUES")
            connection.execute("UPDATE qa_citation SET knowledge_id=2")
        with pytest.raises(QaDiagnosisError, match="不属于"):
            service(connection).load_evidence(1)
        assert not connection.in_transaction

    def test_dangling_original_fails(self, database):
        """损坏的非空切片引用不能静默降级成合法无切片引用。"""
        connection, _ = database
        connection.execute("PRAGMA foreign_keys=OFF")
        with connection:
            connection.execute("UPDATE qa_citation SET chunk_id=999")
        connection.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(QaDiagnosisError, match="原文"):
            service(connection).load_evidence(1)

    def test_read_snapshot_across_concurrent_update(self, database):
        """另一连接在两次读取之间更新引用，当前证据仍来自同一读快照。"""
        connection, path = database
        changed = False

        def concurrent_update(sql):
            """在引用查询执行前，用独立连接提交新引用以验证 WAL 快照。"""
            nonlocal changed
            if "FROM qa_citation c" in sql and not changed:
                changed = True
                with closing(connect_database(path)) as other, other:
                    other.execute("UPDATE qa_citation SET version_id=2")

        connection.set_trace_callback(concurrent_update)
        evidence = service(connection).load_evidence(1)
        connection.set_trace_callback(None)
        assert changed and evidence.citations[0].version_id == 1
        assert connection.execute("SELECT version_id FROM qa_citation").fetchone() == (2,)


class TestDiagnosisModel:
    @pytest.mark.parametrize("kind", [0, 1, 2, 3, None])
    def test_four_suggestions_and_uncertainty_are_read_only(self, database, kind):
        """四类和不确定均只返回建议，不覆盖用户反馈或正式事实。"""
        connection, _ = database
        before = snapshot(connection)
        result = service(connection, AIMessage(content=output(kind))).diagnose(1)
        assert result.suggested_type == kind
        assert result.suggestion.endswith("完整建议  ")
        assert snapshot(connection) == before and not connection.in_transaction

    @pytest.mark.parametrize("reply", [
        '{}', '[]', 'null', '```json\n{}\n```', '{"suggested_type":0',
        '{"suggested_type":0,"suggested_type":1,"reason":"x","suggestion":"y"}',
        '{"suggested_type":NaN,"reason":"x","suggestion":"y"}',
        '{"suggested_type":true,"reason":"x","suggestion":"y"}',
        '{"suggested_type":"0","reason":"x","suggestion":"y"}',
        '{"suggested_type":4,"reason":"x","suggestion":"y"}',
        '{"suggested_type":0,"reason":" ","suggestion":"y"}',
        '{"suggested_type":0,"reason":"x","suggestion":"y","extra":1}',
        AIMessage(content=[{"type": "text", "text": "{}"}]),
    ])
    def test_invalid_output_fails_without_mutation(self, database, reply):
        """完整严格协议验证失败时不猜测类型、不回写半成品。"""
        connection, _ = database
        before = snapshot(connection)
        with pytest.raises(QaDiagnosisError) as error:
            service(connection, reply).diagnose(1)
        assert error.value.code == "QA_DIAGNOSIS_FAILED" and error.value.__cause__ is not None
        assert snapshot(connection) == before and not connection.in_transaction

    def test_model_receives_frozen_evidence_after_snapshot(self, database):
        """调用模型前释放自身读事务，传完整历史证据并明确历史检索现场缺失限制。"""
        connection, _ = database

        def inspect_prompt(prompt):
            """检查模型输入含原始全文，且只读快照已释放。"""
            assert not connection.in_transaction
            messages = prompt.to_messages()
            assert "未选召回" in messages[0].content and "必须返回 null" in messages[0].content
            payload = json.loads(messages[1].content.split("\n", 1)[1])
            assert payload["citations"][0]["content"] == "版本1全文\n条件与例外  "
            assert payload["feedback_content"] == "用户反馈"
            return output()

        assert QaDiagnosisService(connection, RunnableLambda(inspect_prompt)).diagnose(1).suggested_type is None

    def test_outer_transaction_survives_model_failure(self, database):
        """模型故障保持调用方外层事务与先前写入，且不会提交它们。"""
        connection, _ = database
        connection.execute("INSERT INTO category(name) VALUES ('外层写入')")
        before = snapshot(connection)

        def fail_model(_):
            """模拟外部调用异常，确保异常通过稳定业务通道呈现。"""
            raise RuntimeError("injected")

        with pytest.raises(QaDiagnosisError):
            QaDiagnosisService(connection, RunnableLambda(fail_model)).diagnose(1)
        assert connection.in_transaction and snapshot(connection) == before
        connection.rollback()
        assert connection.execute("SELECT name FROM category").fetchall() == []

    def test_database_failure_and_bad_model(self, database):
        """非法模型及关闭连接均转稳定异常，不泄漏 SQLite 错误作为接口。"""
        connection, _ = database
        with pytest.raises(QaDiagnosisError, match="Runnable"):
            QaDiagnosisService(connection, object())
        with closing(sqlite3.connect(":memory:")) as temporary:
            broken = service(temporary)
        with pytest.raises(QaDiagnosisError, match="读取失败"):
            broken.load_evidence(1)
