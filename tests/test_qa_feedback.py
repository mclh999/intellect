"""T5.1 反馈存储层：字段校验、回答引用保留及事务边界验收。"""

from contextlib import closing
from dataclasses import FrozenInstanceError
import sqlite3

import pytest

from intellect.auth.application import AuthorizedApplication
from intellect.auth.service import PermissionDeniedError
from intellect.core import error_codes
from intellect.db import connect_database, initialize_database
from intellect.qa import QaFeedbackError, QaFeedbackService


@pytest.fixture
def database(tmp_path):
    """在临时库构造带历史引用的问答，正式知识当前版本已更新。"""
    path = tmp_path / "feedback.db"
    initialize_database(path)
    with closing(connect_database(path)) as connection:
        with connection:
            kid = connection.execute("INSERT INTO knowledge DEFAULT VALUES").lastrowid
            versions = []
            for number in (1, 2):
                versions.append(connection.execute(
                    "INSERT INTO knowledge_version (knowledge_id,version_no,content,content_hash,change_type) "
                    "VALUES (?, ?, ?, ?, 0)", (kid, number, f"版本 {number} 的完整知识", f"hash-{number}"),
                ).lastrowid)
            connection.execute("UPDATE knowledge SET current_version_id = ? WHERE id = ?", (versions[-1], kid))
            doc = connection.execute(
                "INSERT INTO source_document (title,storage_url,content_hash) VALUES ('证据','archive.txt','doc-hash')",
            ).lastrowid
            chunk = connection.execute(
                "INSERT INTO document_chunk (source_document_id,chunk_index,content,chunk_hash) "
                "VALUES (?,0,'引用时完整原文，包含条件与例外。','chunk-hash')", (doc,),
            ).lastrowid
            record = connection.execute(
                "INSERT INTO qa_record (question,answer,model) VALUES ('问题','原回答全文','model-v1')",
            ).lastrowid
            connection.execute(
                "INSERT INTO qa_citation (qa_record_id,knowledge_id,version_id,chunk_id,score,source) "
                "VALUES (?, ?, ?, ?, 0.8, 'both')", (record, kid, versions[0], chunk),
            )
        yield connection, record


def snapshot(connection):
    """对事实、引用和队列表留完整快照，检测反馈更新的越界写入及半写状态。"""
    names = ("knowledge", "knowledge_version", "knowledge_source", "knowledge_fts", "source_document",
             "document_chunk", "qa_record", "qa_citation", "task_process", "change_log")
    return {name: connection.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall() for name in names}


class TestFeedback:
    @pytest.mark.parametrize("kind", [0, 1, 2, 3])
    def test_all_four_types_preserve_history(self, database, kind):
        """四类反馈均只更新反馈字段，不将历史引用替换成当前版本，也不修改正式知识。"""
        connection, record = database
        before = snapshot(connection)
        service = QaFeedbackService(connection)
        original = service.get(record)
        assert original.feedback_status == 0 and original.feedback_type is None
        text = "反馈全文\n适用条件、否定与例外保留。  \n"
        result = service.update(record, feedback_status=2, feedback_type=kind, feedback_content=text)
        assert result == service.get(record)
        assert result.qa_record_id == record and result.feedback_status == 2
        assert result.feedback_type == kind and result.feedback_content == text
        with pytest.raises(FrozenInstanceError):
            result.feedback_status = 0
        after = snapshot(connection)
        for table in before:
            if table != "qa_record":
                assert after[table] == before[table]
        assert connection.execute("SELECT id,question,answer,model,create_time FROM qa_record").fetchone() == (
            before["qa_record"][0][0], *before["qa_record"][0][1:4], before["qa_record"][0][-1],
        )
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []

    def test_replace_and_clear_feedback(self, database):
        """支持显式重新反馈和清空，原回答、模型与问题始终保留。"""
        connection, record = database
        service = QaFeedbackService(connection)
        service.update(record, feedback_status=2, feedback_type=0, feedback_content="模型误解")
        valid = service.update(record, feedback_status=1, feedback_type=None, feedback_content="已核实有效")
        assert valid.feedback_status == 1 and valid.feedback_type is None
        cleared = service.update(record, feedback_status=0, feedback_type=None, feedback_content=None)
        assert cleared.feedback_status == 0 and cleared.feedback_content is None

    @pytest.mark.parametrize("field,value", [
        ("qa_record_id", True), ("qa_record_id", 0), ("qa_record_id", "1"), ("qa_record_id", -1),
        ("feedback_status", True), ("feedback_status", 3), ("feedback_status", "2"), ("feedback_status", None),
        ("feedback_type", True), ("feedback_type", 4), ("feedback_type", -1), ("feedback_type", "0"),
        ("feedback_content", 123), ("feedback_content", {}),
    ])
    def test_invalid_input_is_rejected(self, database, field, value):
        """反馈枚举严格使用设计取值，拒绝隐式转换与非法正文类型。"""
        connection, record = database
        before = snapshot(connection)
        payload = dict(qa_record_id=record, feedback_status=2, feedback_type=0, feedback_content="说明")
        payload[field] = value
        with pytest.raises(QaFeedbackError) as error:
            QaFeedbackService(connection).update(**payload)
        assert error.value.code == error_codes.QA_FEEDBACK_FAILED
        assert snapshot(connection) == before and not connection.in_transaction

    def test_missing_record_is_not_created(self, database):
        """读写缺失记录均报业务异常，反馈服务不能创建原回答。"""
        connection, _ = database
        before = snapshot(connection)
        service = QaFeedbackService(connection)
        with pytest.raises(QaFeedbackError, match="不存在"):
            service.get(999)
        with pytest.raises(QaFeedbackError, match="不存在"):
            service.update(999, feedback_status=2, feedback_type=3, feedback_content="不存在")
        assert snapshot(connection) == before


class TestTransactionBoundary:
    def test_database_failure_is_atomic(self, database):
        """反馈写入触发数据库异常时整体回滚，异常保留底层原因且连接可复用。"""
        connection, record = database
        connection.execute("CREATE TEMP TRIGGER fail_feedback AFTER UPDATE ON qa_record "
                           "BEGIN SELECT RAISE(ABORT,'injected'); END")
        before = snapshot(connection)
        with pytest.raises(QaFeedbackError, match="更新失败") as error:
            QaFeedbackService(connection).update(record, feedback_status=2, feedback_type=0, feedback_content="失败")
        assert isinstance(error.value.__cause__, sqlite3.Error)
        assert snapshot(connection) == before and not connection.in_transaction

    def test_failure_after_update_preserves_outer_transaction(self, database, monkeypatch):
        """回读失败时撤销已更新反馈，保留调用方先前的未提交操作。"""
        connection, record = database
        connection.execute("INSERT INTO category(name) VALUES ('外层写入')")
        service = QaFeedbackService(connection)
        original_get = service.get
        calls = 0

        def fail_on_second_get(qa_record_id):
            """在完成反馈更新后的回读阶段注入业务异常。"""
            nonlocal calls
            calls += 1
            if calls == 2:
                raise QaFeedbackError("回读失败")
            return original_get(qa_record_id)

        before = snapshot(connection)
        monkeypatch.setattr(service, "get", fail_on_second_get)
        with pytest.raises(QaFeedbackError, match="回读失败"):
            service.update(record, feedback_status=2, feedback_type=0, feedback_content="不应保留")
        assert connection.in_transaction and snapshot(connection) == before
        assert connection.execute("SELECT name FROM category").fetchone() == ("外层写入",)
        connection.rollback()

    def test_success_does_not_commit_outer_transaction(self, database):
        """成功仅释放保存点，调用方仍能整体回滚反馈修改。"""
        connection, record = database
        before = snapshot(connection)
        connection.execute("BEGIN IMMEDIATE")
        QaFeedbackService(connection).update(record, feedback_status=2, feedback_type=3, feedback_content="待提交")
        assert connection.in_transaction
        connection.rollback()
        assert snapshot(connection) == before

    def test_read_database_failure_is_business_error(self, database):
        """读取被数据库拒绝时返回稳定业务错误，不暴露原始驱动异常作为外部契约。"""
        connection, record = database

        def authorize(action, table, column, database_name, trigger):
            """仅拒绝读取问答表，模拟驱动读取失败。"""
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == "qa_record" else sqlite3.SQLITE_OK

        connection.set_authorizer(authorize)
        try:
            with pytest.raises(QaFeedbackError, match="读取失败") as error:
                QaFeedbackService(connection).get(record)
            assert isinstance(error.value.__cause__, sqlite3.Error)
        finally:
            connection.set_authorizer(None)

    def test_external_feedback_action_remains_denied(self, database):
        """没有新增未经评审的操作权限，管理员也不能直接调用未知反馈入口。"""
        connection, record = database
        app = AuthorizedApplication(connection)
        token = app.auth.login("admin", "12345")
        with pytest.raises(PermissionDeniedError):
            app.execute(token, "qa.feedback", qa_record_id=record)
