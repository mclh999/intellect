"""T5.8：知识启停、事务回滚、FTS 与管理员权限的隔离库验收。"""

from contextlib import closing
import json
import sqlite3

import pytest

from intellect.auth.application import AuthorizedApplication, OperationUnavailableError
from intellect.auth.service import PermissionDeniedError
from intellect.db import connect_database, initialize_database
from intellect.knowledge import KnowledgeManagementError, KnowledgeStatusService
from intellect.knowledge import status as status_module
from intellect.knowledge.fts import refresh_knowledge
from intellect.search.fts import FtsSearchService


@pytest.fixture
def connection(tmp_path):
    """创建独立临时事实库，结束时关闭连接。"""
    path = tmp_path / "status.db"
    initialize_database(path)
    with closing(connect_database(path)) as database:
        yield database


@pytest.fixture
def knowledge(connection):
    """准备已同步知识、历史版本及别名分类，测试状态变化不损害正文和元数据。"""
    with connection:
        model = connection.execute(
            "INSERT INTO embedding_model (model_name, dimension) VALUES ('test', 3)",
        ).lastrowid
        kid = connection.execute("INSERT INTO knowledge DEFAULT VALUES").lastrowid
        version = connection.execute(
            "INSERT INTO knowledge_version (knowledge_id, version_no, title, content, content_hash, change_type) "
            "VALUES (?, 1, '事务', '事务保证原子性。条件与例外必须保留。', 'test-hash', 0)", (kid,),
        ).lastrowid
        connection.execute(
            "UPDATE knowledge SET current_version_id = ?, indexed_version_id = ?, "
            "indexed_embedding_model_id = ? WHERE id = ?", (version, version, model, kid),
        )
        connection.execute("INSERT INTO alias (owner_type, owner_id, name, origin) VALUES (0, ?, '原子操作', 1)", (kid,))
        category = connection.execute("INSERT INTO category (name) VALUES ('数据库')").lastrowid
        connection.execute("INSERT INTO knowledge_category (knowledge_id, category_id) VALUES (?, ?)", (kid, category))
        refresh_knowledge(connection, kid)
    return kid, version, model


def snapshot(connection):
    """保留所有受影响表的逐行快照，失败后比较以检测半写状态。"""
    tables = ("knowledge", "knowledge_version", "knowledge_source", "alias", "category",
              "knowledge_category", "task_process", "change_log", "knowledge_fts")
    return {table: connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables}


class TestStatusTransition:
    def test_disable_enable_and_audit(self, connection, knowledge):
        """停用清空标记并移出 FTS，启用恢复全文索引和重建任务，历史与元数据保持原样。"""
        kid, version, model = knowledge
        service = KnowledgeStatusService(connection)
        before = snapshot(connection)
        assert FtsSearchService(connection).search("事务")[0].knowledge_id == kid
        disabled = service.set_status(kid, 1, reason="知识过期", operator="system")
        assert disabled.status == 1 and disabled.current_version_id == version
        assert disabled.indexed_version_id is None and disabled.indexed_embedding_model_id is None
        assert FtsSearchService(connection).search("事务") == []
        assert connection.execute("SELECT count(*) FROM knowledge_fts").fetchone()[0] == 0
        enabled = service.set_status(kid, 0, reason="核验后恢复", operator="1")
        assert enabled.status == 0 and enabled.indexed_version_id is None
        assert enabled.indexed_embedding_model_id is None
        assert FtsSearchService(connection).search("原子操作")[0].version_id == version
        assert FtsSearchService(connection).search("数据库")[0].knowledge_id == kid
        tasks = connection.execute(
            "SELECT task_type, knowledge_id, version_id, operation, status, retry_count, "
            "source_document_id, chunk_batch, parse_config, chunk_count, extract_config FROM task_process ORDER BY id",
        ).fetchall()
        assert tasks == [(1, kid, version, op, 0, 0, None, None, None, None, None) for op in (1, 0)]
        logs = connection.execute(
            "SELECT target_type, target_id, old_value, new_value, change_reason, operator_id FROM change_log ORDER BY id",
        ).fetchall()
        assert [(r[0], r[1], r[4], r[5]) for r in logs] == [
            (1, kid, "知识过期", "system"), (1, kid, "核验后恢复", "1"),
        ]
        assert json.loads(logs[0][2])["indexed_embedding_model_id"] == model
        assert json.loads(logs[0][3])["indexed_version_id"] is None
        assert json.loads(logs[1][2])["status"] == 1
        assert json.loads(logs[1][3])["status"] == 0
        after = snapshot(connection)
        for table in ("knowledge_version", "knowledge_source", "alias", "category", "knowledge_category"):
            assert after[table] == before[table]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []

    @pytest.mark.parametrize("state", [0, 1])
    def test_same_state_is_noop(self, connection, knowledge, state):
        """重复状态请求不增加任务或日志，也不改动向量同步进度。"""
        kid, _, _ = knowledge
        service = KnowledgeStatusService(connection)
        service.set_status(kid, state, reason="首次设置")
        before, changes = snapshot(connection), connection.total_changes
        service.set_status(kid, state, reason="重复请求")
        assert snapshot(connection) == before and connection.total_changes == changes

    @pytest.mark.parametrize("kid,state,reason", [
        (True, 1, "原因"), (0, 1, "原因"), ("1", 1, "原因"),
        (1, True, "原因"), (1, 2, "原因"), (1, "1", "原因"),
        (1, 1, ""), (1, 1, "  "), (1, 1, None), (999, 1, "原因"),
    ])
    def test_invalid_request_has_no_effect(self, connection, knowledge, kid, state, reason):
        """非法参数与不存在的知识报业务错误，不产生任何业务变更。"""
        before = snapshot(connection)
        with pytest.raises(KnowledgeManagementError):
            KnowledgeStatusService(connection).set_status(kid, state, reason=reason)
        assert snapshot(connection) == before

    def test_missing_or_foreign_current_version(self, connection, knowledge):
        """当前版本缺失或归属其他知识时拒绝启停，不发布错误同步任务。"""
        kid, version, _ = knowledge
        with connection:
            other = connection.execute("INSERT INTO knowledge DEFAULT VALUES").lastrowid
        service = KnowledgeStatusService(connection)
        for current in (None, version):
            with connection:
                connection.execute("UPDATE knowledge SET current_version_id = ? WHERE id = ?", (current, other))
            before = snapshot(connection)
            with pytest.raises(KnowledgeManagementError, match="当前版本"):
                service.set_status(other, 1, reason="拒绝损坏状态")
            assert snapshot(connection) == before


class TestAtomicBoundary:
    @pytest.mark.parametrize("table", ["task_process", "change_log"])
    @pytest.mark.parametrize("target", [0, 1])
    def test_late_sql_failure_rolls_back(self, connection, knowledge, table, target):
        """任务或日志写入中断时，状态、同步标记、FTS 和其他写入全部回滚。"""
        kid, _, _ = knowledge
        service = KnowledgeStatusService(connection)
        if target == 0:
            service.set_status(kid, 1, reason="准备停用状态")
        connection.execute(
            f"CREATE TEMP TRIGGER fail_status BEFORE INSERT ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'injected'); END",
        )
        before = snapshot(connection)
        with pytest.raises(KnowledgeManagementError, match="提交失败") as error:
            service.set_status(kid, target, reason="应整体回滚")
        assert isinstance(error.value.__cause__, sqlite3.Error)
        assert snapshot(connection) == before and not connection.in_transaction

    def test_fts_failure_and_outer_transaction(self, connection, knowledge, monkeypatch):
        """FTS 中途失败回滚服务保存点，调用方在途写入仍可自行回滚。"""
        kid, _, _ = knowledge
        connection.execute("INSERT INTO category (name) VALUES ('外层写入')")
        before = snapshot(connection)

        def fail_after_refresh(database, knowledge_id):
            """模拟 FTS 已变化后失败，检测保存点是否恢复索引。"""
            refresh_knowledge(database, knowledge_id)
            raise RuntimeError("FTS 中途失败")

        monkeypatch.setattr(status_module, "refresh_knowledge", fail_after_refresh)
        with pytest.raises(RuntimeError):
            KnowledgeStatusService(connection).set_status(kid, 1, reason="中途失败")
        assert connection.in_transaction and snapshot(connection) == before
        connection.rollback()
        assert connection.execute("SELECT count(*) FROM category WHERE name = '外层写入'").fetchone()[0] == 0

    def test_success_does_not_commit_outer_transaction(self, connection, knowledge):
        """服务成功也不提交调用方事务，调用方回滚恢复所有状态与索引。"""
        kid, _, _ = knowledge
        before = snapshot(connection)
        connection.execute("BEGIN IMMEDIATE")
        KnowledgeStatusService(connection).set_status(kid, 1, reason="待外层确认")
        assert connection.in_transaction
        connection.rollback()
        assert snapshot(connection) == before


class TestAuthorizedEntry:
    def test_admin_actor_and_regular_denial(self, connection, knowledge):
        """使用已有写权限：管理员操作者来自会话，普通用户不能执行启停。"""
        kid, _, _ = knowledge
        app = AuthorizedApplication(connection)
        admin = app.auth.login("admin", "12345")
        app.execute(admin, "user.create", name="reader", password="pw")
        reader = app.auth.login("reader", "pw")
        with pytest.raises(PermissionDeniedError):
            app.execute(reader, "knowledge.write", operation="set_status", knowledge_id=kid, status=1, reason="禁止")
        result = app.execute(admin, "knowledge.write", operation="set_status", knowledge_id=kid,
                             status=1, reason="停用", operator="伪造")
        assert result.status == 1
        assert connection.execute("SELECT operator_id FROM change_log").fetchone()[0] == "1"
        with pytest.raises(OperationUnavailableError):
            app.execute(reader, "knowledge.read", knowledge_id=kid)
        app.execute(admin, "knowledge.write", operation="set_status", knowledge_id=kid, status=0, reason="恢复")
        assert app.execute(reader, "knowledge.read", knowledge_id=kid)["knowledge_id"] == kid
        with pytest.raises(OperationUnavailableError):
            app.execute(admin, "knowledge.write", operation="replace")
