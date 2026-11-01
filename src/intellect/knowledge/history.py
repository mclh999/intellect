"""T5.4：受信任内部调用的历史查询与完整内容对比，不执行回滚。"""

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4

from intellect.knowledge._common import KnowledgeManagementError, require_id


@dataclass(frozen=True)
class KnowledgeVersion:
    id: int
    knowledge_id: int
    version_no: int
    title: str | None
    content: str
    content_hash: str
    change_type: int
    ref_type: int | None
    ref_id: int | None
    change_reason: str | None
    created_by: str | None
    create_time: str


@dataclass(frozen=True)
class KnowledgeHistory:
    knowledge_id: int
    status: int
    current_version_id: int | None
    versions: tuple[KnowledgeVersion, ...]


@dataclass(frozen=True)
class VersionComparison:
    knowledge_id: int
    status: int
    current: KnowledgeVersion
    target: KnowledgeVersion

    def render(self) -> str:
        """以当前与目标两段全文展示差异基线；不裁剪条件、空白或例外。"""
        return (
            f"知识 {self.knowledge_id}（状态 {self.status}）\n"
            f"当前版本 {self.current.version_no}（ID {self.current.id}）\n"
            f"标题：{self.current.title if self.current.title is not None else '（无标题）'}\n"
            f"正文：\n{self.current.content}\n\n"
            f"目标版本 {self.target.version_no}（ID {self.target.id}）\n"
            f"标题：{self.target.title if self.target.title is not None else '（无标题）'}\n"
            f"正文：\n{self.target.content}"
        )


@contextmanager
def _snapshot(connection: sqlite3.Connection):
    """以保存点建立一致读快照，结束或失败均保留调用方外层事务。"""
    name = "history_" + uuid4().hex
    connection.execute(f"SAVEPOINT {name}")
    try:
        yield
        connection.execute(f"RELEASE SAVEPOINT {name}")
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {name}")
        connection.execute(f"RELEASE SAVEPOINT {name}")
        raise


class KnowledgeHistoryService:
    """内部只读原语，可追溯停用知识；外部入口仍须按设计另行授权。"""

    def __init__(self, connection: sqlite3.Connection):
        """复用调用方连接，不关闭连接、不写入知识、索引或审计表。"""
        self.connection = connection

    def list_versions(self, knowledge_id: int) -> KnowledgeHistory:
        """按版本号倒序返回全部不可变历史及同一快照的当前指针；空指针合法。"""
        require_id(knowledge_id)
        try:
            with _snapshot(self.connection):
                row = self.connection.execute(
                    "SELECT status, current_version_id FROM knowledge WHERE id = ?",
                    (knowledge_id,),
                ).fetchone()
                if row is None:
                    raise KnowledgeManagementError("知识不存在", context={"knowledge_id": knowledge_id})
                versions = tuple(KnowledgeVersion(*version) for version in self.connection.execute(
                    "SELECT id, knowledge_id, version_no, title, content, content_hash, change_type, "
                    "ref_type, ref_id, change_reason, created_by, create_time "
                    "FROM knowledge_version WHERE knowledge_id = ? ORDER BY version_no DESC",
                    (knowledge_id,),
                ))
                if row[1] is not None and not any(version.id == row[1] for version in versions):
                    raise KnowledgeManagementError("当前版本不属于该知识", context={"knowledge_id": knowledge_id})
                return KnowledgeHistory(knowledge_id, row[0], row[1], versions)
        except sqlite3.Error as exc:
            raise KnowledgeManagementError("历史版本查询失败", context={"knowledge_id": knowledge_id}) from exc

    def compare(self, knowledge_id: int, target_version_id: int) -> VersionComparison:
        """将目标版本与快照当前版本对比；跨知识、缺失版本和空当前指针均拒绝。"""
        require_id(target_version_id)
        history = self.list_versions(knowledge_id)
        versions = {version.id: version for version in history.versions}
        if history.current_version_id is None:
            raise KnowledgeManagementError("知识尚无当前版本", context={"knowledge_id": knowledge_id})
        if target_version_id not in versions:
            raise KnowledgeManagementError("目标版本不存在或不属于该知识", context={
                "knowledge_id": knowledge_id, "target_version_id": target_version_id,
            })
        return VersionComparison(knowledge_id, history.status,
                                 versions[history.current_version_id], versions[target_version_id])
