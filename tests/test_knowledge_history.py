"""T5.4：完整历史、对比展示、版本归属与只读快照的隔离库验收。"""

from contextlib import closing
from dataclasses import FrozenInstanceError
import sqlite3

import pytest

from intellect.auth.application import AuthorizedApplication
from intellect.auth.service import PermissionDeniedError
from intellect.db import connect_database, initialize_database
from intellect.knowledge import KnowledgeHistoryService, KnowledgeManagementError


@pytest.fixture
def connection(tmp_path):
    """建立隔离事实库并在测试结束关闭，不访问个人数据。"""
    path = tmp_path / "history.db"
    initialize_database(path)
    with closing(connect_database(path)) as database:
        yield database


def seed(connection):
    """创建包含标题变化、纠错和回滚的历史，版本号故意留空档验证排序。"""
    with connection:
        knowledge_id = connection.execute("INSERT INTO knowledge DEFAULT VALUES").lastrowid
        ids = []
        for number, title, content, kind in (
            (1, None, "仅在条件 A 下成立。\n例外：不得删除！  \n", 0),
            (3, "新标题", "仅在条件 A 下成立。\n例外：不得删除！  \n", 2),
            (4, "回滚标题", "恢复内容\n条件 B，数值 0.80。", 3),
        ):
            ids.append(connection.execute(
                "INSERT INTO knowledge_version (knowledge_id, version_no, title, content, "
                "content_hash, change_type, change_reason, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (knowledge_id, number, title, content, f"hash-{number}", kind, f"原因 {number}", "system"),
            ).lastrowid)
        connection.execute("UPDATE knowledge SET current_version_id = ? WHERE id = ?", (ids[-1], knowledge_id))
    return knowledge_id, ids


class TestHistory:
    def test_all_versions_and_metadata(self, connection):
        """倒序返回完整历史、可空标题、原因、操作者、哈希和创建时间。"""
        knowledge_id, ids = seed(connection)
        result = KnowledgeHistoryService(connection).list_versions(knowledge_id)
        assert result.current_version_id == ids[-1] and result.status == 0
        assert [v.version_no for v in result.versions] == [4, 3, 1]
        assert [v.change_type for v in result.versions] == [3, 2, 0]
        first = result.versions[-1]
        assert first.title is None and first.content.endswith("删除！  \n")
        assert first.content_hash == "hash-1" and first.change_reason == "原因 1"
        assert first.created_by == "system" and first.create_time
        assert first.ref_type is None and first.ref_id is None
        with pytest.raises(FrozenInstanceError):
            first.content = "覆盖历史"
        assert not connection.in_transaction

    def test_comparison_full_text_and_current_target(self, connection):
        """展示两份完整正文及标题，并保留预览时当前版本以供后续并发校验。"""
        knowledge_id, ids = seed(connection)
        service = KnowledgeHistoryService(connection)
        result = service.compare(knowledge_id, ids[0])
        assert result.current.id == ids[-1] and result.target.id == ids[0]
        text = result.render()
        assert result.current.content in text and result.target.content in text
        assert "回滚标题" in text and "（无标题）" in text
        assert f"ID {ids[-1]}" in text and f"ID {ids[0]}" in text
        same = service.compare(knowledge_id, ids[-1])
        assert same.current == same.target

    def test_title_only_change_and_disabled_knowledge(self, connection):
        """标题独立版本和停用知识仍可内部追溯，保留其停用状态。"""
        knowledge_id, ids = seed(connection)
        with connection:
            connection.execute("UPDATE knowledge SET status = 1, current_version_id = ? WHERE id = ?", (ids[1], knowledge_id))
        result = KnowledgeHistoryService(connection).compare(knowledge_id, ids[0])
        assert result.status == 1
        assert result.current.content == result.target.content
        assert result.current.title != result.target.title

    @pytest.mark.parametrize("value", [0, -1, True, "1", None, 1.5])
    def test_invalid_ids(self, connection, value):
        """拒绝非法知识或版本 ID，布尔和字符串不能隐式转成整数。"""
        service = KnowledgeHistoryService(connection)
        with pytest.raises(KnowledgeManagementError):
            service.list_versions(value)
        with pytest.raises(KnowledgeManagementError):
            service.compare(1, value)

    def test_missing_and_foreign_versions(self, connection):
        """不存在的知识与版本、跨知识目标都报业务异常且不泄漏其他知识正文。"""
        knowledge_id, ids = seed(connection)
        other_id, other_versions = seed(connection)
        service = KnowledgeHistoryService(connection)
        with pytest.raises(KnowledgeManagementError, match="知识不存在"):
            service.list_versions(999)
        for target in (999, other_versions[0]):
            with pytest.raises(KnowledgeManagementError, match="不属于"):
                service.compare(knowledge_id, target)
        assert service.compare(other_id, other_versions[0]).knowledge_id == other_id
        with connection:
            connection.execute("UPDATE knowledge SET current_version_id = ? WHERE id = ?", (other_versions[0], knowledge_id))
        with pytest.raises(KnowledgeManagementError, match="当前版本不属于"):
            service.compare(knowledge_id, ids[0])

    def test_null_pointer_and_empty_history(self, connection):
        """无当前指针可列历史但不可对比，不伪造当前版本。"""
        knowledge_id, ids = seed(connection)
        with connection:
            connection.execute("UPDATE knowledge SET current_version_id = NULL WHERE id = ?", (knowledge_id,))
            empty_id = connection.execute("INSERT INTO knowledge DEFAULT VALUES").lastrowid
        service = KnowledgeHistoryService(connection)
        assert len(service.list_versions(knowledge_id).versions) == 3
        assert service.list_versions(empty_id).versions == ()
        with pytest.raises(KnowledgeManagementError, match="尚无当前版本"):
            service.compare(knowledge_id, ids[0])


class TestReadBoundary:
    def test_no_writes_and_outer_transaction_preserved(self, connection):
        """成功和失败的读取均不提交调用方修改，也不写知识、日志、索引或任务。"""
        knowledge_id, ids = seed(connection)
        connection.execute("INSERT INTO category (name) VALUES ('外层未提交')")
        before = connection.total_changes
        service = KnowledgeHistoryService(connection)
        assert service.compare(knowledge_id, ids[0]).current.id == ids[-1]
        with pytest.raises(KnowledgeManagementError):
            service.compare(999, ids[0])
        assert connection.in_transaction and connection.total_changes == before
        connection.rollback()
        assert connection.execute("SELECT count(*) FROM category").fetchone()[0] == 0

    def test_database_failure_releases_savepoint(self, connection):
        """底层读取故障转业务错误，清理自身保存点并保持连接可用。"""
        knowledge_id, _ = seed(connection)

        def authorize(action, table, column, database, trigger):
            """模拟版本表读取失败，其余事务控制正常执行。"""
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == "knowledge_version" else sqlite3.SQLITE_OK

        connection.set_authorizer(authorize)
        try:
            with pytest.raises(KnowledgeManagementError, match="查询失败") as error:
                KnowledgeHistoryService(connection).list_versions(knowledge_id)
            assert isinstance(error.value.__cause__, sqlite3.Error)
        finally:
            connection.set_authorizer(None)
        assert not connection.in_transaction
        assert len(KnowledgeHistoryService(connection).list_versions(knowledge_id).versions) == 3

    def test_concurrent_update_keeps_one_snapshot(self, connection):
        """当前指针读取后另一连接发布新版本，当前查询仍返回旧快照的完整内容。"""
        knowledge_id, ids = seed(connection)
        path = connection.execute("PRAGMA database_list").fetchone()[2]

        class ConcurrentConnection:
            def execute(self, sql, parameters=()):
                """在读取版本前通过独立 WAL 连接提交更新，制造真实并发窗口。"""
                if "FROM knowledge_version" in sql:
                    with closing(connect_database(path)) as other, other:
                        new_id = other.execute(
                            "INSERT INTO knowledge_version (knowledge_id, version_no, content, content_hash, change_type) "
                            "VALUES (?, 5, '并发正文', 'hash-5', 2)", (knowledge_id,),
                        ).lastrowid
                        other.execute("UPDATE knowledge SET current_version_id = ? WHERE id = ?", (new_id, knowledge_id))
                return connection.execute(sql, parameters)

        result = KnowledgeHistoryService(ConcurrentConnection()).compare(knowledge_id, ids[0])
        assert result.current.id == ids[-1] and result.current.content != "并发正文"
        refreshed = KnowledgeHistoryService(connection).list_versions(knowledge_id)
        assert refreshed.versions[0].version_no == 5
        assert refreshed.current_version_id == refreshed.versions[0].id

    def test_external_unknown_history_action_still_denied(self, connection):
        """不新增未评审外部权限，管理员也不能调用未知的历史查询操作。"""
        app = AuthorizedApplication(connection)
        token = app.auth.login("admin", "12345")
        with pytest.raises(PermissionDeniedError):
            app.execute(token, "knowledge.history", knowledge_id=1)
