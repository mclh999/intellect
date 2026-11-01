"""T5.5：回滚预览、来源选择、版本竞争、权限及原子性验收。"""

from contextlib import closing
import json

import pytest

from intellect.auth.application import AuthorizedApplication
from intellect.auth.service import PermissionDeniedError
from intellect.db import connect_database, initialize_database
from intellect.knowledge import KnowledgeManagementError, KnowledgeRollbackService
from intellect.knowledge import rollback as rollback_module
from intellect.knowledge.fts import refresh_knowledge
from intellect.knowledge.hashing import knowledge_hash


@pytest.fixture
def database(tmp_path):
    """创建带两份完整版本、直接/补充/反例来源的隔离数据库。"""
    path = tmp_path / "rollback.db"
    initialize_database(path)
    with closing(connect_database(path)) as connection:
        with connection:
            kid = connection.execute("INSERT INTO knowledge DEFAULT VALUES").lastrowid
            versions = []
            for number, title, content in ((1, None, "旧正文\n条件 A。例外不裁剪。  \n"), (3, "当前标题", "当前正文，条件 B。")):
                versions.append(connection.execute(
                    "INSERT INTO knowledge_version (knowledge_id, version_no, title, content, content_hash, change_type) "
                    "VALUES (?, ?, ?, ?, ?, 0)", (kid, number, title, content, knowledge_hash(content)),
                ).lastrowid)
            connection.execute("UPDATE knowledge SET current_version_id = ? WHERE id = ?", (versions[-1], kid))
            doc = connection.execute(
                "INSERT INTO source_document (title, storage_url, content_hash) VALUES ('原始文档', 'test.txt', 'doc-hash')",
            ).lastrowid
            sources = []
            for index, role in enumerate((0, 1, 1, 2)):
                chunk = connection.execute(
                    "INSERT INTO document_chunk (source_document_id, chunk_index, content, chunk_hash, location_meta) "
                    "VALUES (?, ?, ?, ?, ?)", (doc, index, f"完整证据 {index}", f"chunk-{index}", '{"page":1}'),
                ).lastrowid
                sources.append(connection.execute(
                    "INSERT INTO knowledge_source (knowledge_id, chunk_id, source_role) VALUES (?, ?, ?)",
                    (kid, chunk, role),
                ).lastrowid)
            refresh_knowledge(connection, kid)
        yield connection, kid, versions, sources


def snapshot(connection):
    """记录事实、证据、索引及工作队列表的完整快照，用于检测失败半写。"""
    return {name: connection.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall() for name in (
        "knowledge", "knowledge_version", "knowledge_source", "document_chunk", "source_document",
        "knowledge_fts", "task_process", "change_log",
    )}


def commit(database, **overrides):
    """按预览基线提交，允许各测试替换目标、来源或版本以制造错误。"""
    connection, kid, versions, sources = database
    payload = dict(knowledge_id=kid, target_version_id=versions[0], expected_current_version_id=versions[-1],
                   remove_source_ids=[sources[1]], reason="恢复条件 A", operator="system")
    payload.update(overrides)
    return KnowledgeRollbackService(connection).commit(**payload)


class TestRollback:
    def test_preview_and_atomic_commit(self, database):
        """预览完整证据；回滚创建新版本，准确删除所选补充关联并保留所有历史和原文。"""
        connection, kid, versions, sources = database
        before = snapshot(connection)
        preview = KnowledgeRollbackService(connection).preview(kid, versions[0])
        assert snapshot(connection) == before
        assert [s.id for s in preview.supplement_sources] == sources[1:3]
        assert preview.supplement_sources[0].content == "完整证据 1"
        assert preview.supplement_sources[0].location_meta == '{"page":1}'
        assert preview.supplement_sources[0].document_title == "原始文档"
        result = commit(database)
        assert result.current.id not in versions and result.current.version_no == 4
        assert result.current.title is None and result.current.content == preview.comparison.target.content
        assert result.current.change_type == 3 and result.current.created_by == "system"
        assert result.current.change_reason == "恢复条件 A"
        assert result.current.content_hash == knowledge_hash(result.current.content)
        assert result.current.ref_type is None and result.current.ref_id is None
        assert connection.execute("SELECT id FROM knowledge_source ORDER BY id").fetchall() == [(s,) for s in (sources[0], sources[2], sources[3])]
        after = snapshot(connection)
        assert after["knowledge_version"][:2] == before["knowledge_version"]
        for name in ("document_chunk", "source_document"):
            assert after[name] == before[name]
        assert connection.execute("SELECT version_id FROM knowledge_fts WHERE rowid = ?", (kid,)).fetchone() == (result.current.id,)
        assert connection.execute("SELECT task_type,knowledge_id,version_id,operation,status FROM task_process").fetchone() == (1, kid, result.current.id, 0, 0)
        row = connection.execute("SELECT target_type,target_id,old_value,new_value,change_reason,operator_id FROM change_log").fetchone()
        assert row[:2] == (1, kid) and row[4:] == ("恢复条件 A", "system")
        assert json.loads(row[2])["current_version_id"] == versions[-1]
        assert json.loads(row[3])["target_version_id"] == versions[0]
        assert json.loads(row[3])["removed_sources"][0]["id"] == sources[1]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []

    def test_stale_preview_rejected(self, database):
        """另一连接完成回滚后，旧预览不能覆盖新版本。"""
        connection, _, _, _ = database
        path = connection.execute("PRAGMA database_list").fetchone()[2]
        with closing(connect_database(path)) as other:
            commit((other, *database[1:]))
        before = snapshot(connection)
        with pytest.raises(KnowledgeManagementError, match="重新预览"):
            commit(database)
        assert snapshot(connection) == before

    def test_max_version_and_keep_all_sources(self, database):
        """版本号按历史最大值递增，空选择保留全部来源，重复回滚仍创建新版本。"""
        connection, kid, versions, _ = database
        first = commit(database, remove_source_ids=[])
        second = commit(database, expected_current_version_id=first.current.id, remove_source_ids=[])
        assert second.current.version_no == 5
        assert second.current.content == first.current.content
        assert connection.execute("SELECT count(*) FROM knowledge_source").fetchone()[0] == 4
        assert KnowledgeRollbackService(connection).preview(kid, versions[0]).comparison.current.id == second.current.id

    @pytest.mark.parametrize("selection", [[1], [4], [999], [2, 2], [True], "2", None])
    def test_invalid_source_selection(self, database, selection):
        """拒绝直接/反例来源、未知关联、重复或非法输入，不删除任何证据。"""
        connection = database[0]
        before = snapshot(connection)
        with pytest.raises(KnowledgeManagementError):
            commit(database, remove_source_ids=selection)
        assert snapshot(connection) == before

    def test_foreign_target_and_source(self, database):
        """其他知识的版本及补充来源均不能混入当前回滚。"""
        connection, kid, versions, _ = database
        with connection:
            other = connection.execute("INSERT INTO knowledge DEFAULT VALUES").lastrowid
            version = connection.execute(
                "INSERT INTO knowledge_version (knowledge_id,version_no,content,content_hash,change_type) "
                "VALUES (?,1,'外部知识','hash',0)", (other,),
            ).lastrowid
            source = connection.execute(
                "INSERT INTO knowledge_source (knowledge_id,chunk_id,source_role) VALUES (?,1,1)", (other,),
            ).lastrowid
        before = snapshot(connection)
        for params in ({"target_version_id": version}, {"remove_source_ids": [source]}):
            with pytest.raises(KnowledgeManagementError):
                commit(database, **params)
            assert snapshot(connection) == before

    @pytest.mark.parametrize("table", ["knowledge_version", "task_process", "change_log"])
    def test_failure_rolls_back(self, database, table):
        """版本、同步任务或审计写入失败时恢复全文、来源、当前指针和 FTS。"""
        connection = database[0]
        connection.execute(f"CREATE TEMP TRIGGER fail BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT,'injected'); END")
        before = snapshot(connection)
        with pytest.raises(KnowledgeManagementError, match="提交失败"):
            commit(database)
        assert snapshot(connection) == before and not connection.in_transaction

    def test_fts_failure_and_outer_transaction(self, database, monkeypatch):
        """FTS 已写入后失败也整体回滚，保留外层事务的独立写入。"""
        connection = database[0]
        connection.execute("INSERT INTO category(name) VALUES ('外层')")
        before = snapshot(connection)

        def fail(database_connection, knowledge_id):
            """更新 FTS 后注入异常以检查所有已完成步骤的回滚。"""
            refresh_knowledge(database_connection, knowledge_id)
            raise RuntimeError("FTS failure")

        monkeypatch.setattr(rollback_module, "refresh_knowledge", fail)
        with pytest.raises(RuntimeError):
            commit(database)
        assert connection.in_transaction and snapshot(connection) == before
        assert connection.execute("SELECT name FROM category").fetchone() == ("外层",)
        connection.rollback()

    def test_authorized_entry(self, database):
        """管理员经已有权限预览和提交，普通用户拒绝，日志操作者由会话覆盖。"""
        connection, kid, versions, _ = database
        app = AuthorizedApplication(connection)
        admin = app.auth.login("admin", "12345")
        app.execute(admin, "user.create", name="reader", password="pw")
        reader = app.auth.login("reader", "pw")
        for operation in ("preview", "commit"):
            with pytest.raises(PermissionDeniedError):
                app.execute(reader, "knowledge.rollback", operation=operation)
        preview = app.execute(admin, "knowledge.rollback", operation="preview", knowledge_id=kid, target_version_id=versions[0])
        result = app.execute(admin, "knowledge.rollback", operation="commit", knowledge_id=kid,
                             target_version_id=versions[0], expected_current_version_id=preview.comparison.current.id,
                             remove_source_ids=[], reason="恢复", operator="伪造")
        assert result.current.created_by == "1"
        assert connection.execute("SELECT operator_id FROM change_log").fetchone() == ("1",)

    def test_success_preserves_outer_transaction(self, database):
        """成功回滚只释放服务保存点，外层回滚仍可撤销全部业务变化。"""
        connection = database[0]
        before = snapshot(connection)
        connection.execute("BEGIN IMMEDIATE")
        commit(database)
        assert connection.in_transaction
        connection.rollback()
        assert snapshot(connection) == before

    def test_number_uses_maximum_not_current(self, database):
        """即使当前指针处于较早历史，新增序号仍大于所有历史版本，索引保持过期标记。"""
        connection, kid, versions, _ = database
        with connection:
            connection.execute("UPDATE knowledge SET current_version_id = ?, indexed_version_id = ? WHERE id = ?",
                               (versions[0], versions[-1], kid))
        result = commit(database, expected_current_version_id=versions[0], remove_source_ids=[])
        assert result.current.version_no == 4
        indexed = connection.execute("SELECT indexed_version_id FROM knowledge WHERE id = ?", (kid,)).fetchone()[0]
        assert indexed == versions[-1] and indexed != result.current.id
