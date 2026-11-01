"""T5.8：知识启停、FTS、同步任务和审计在同一 SQLite 事务提交。"""

from dataclasses import asdict, dataclass
import json
import sqlite3

from intellect.knowledge._common import KnowledgeManagementError, atomic, require_enum, require_id
from intellect.knowledge.fts import refresh_knowledge


@dataclass(frozen=True)
class KnowledgeState:
    id: int
    status: int
    current_version_id: int | None
    indexed_version_id: int | None
    indexed_embedding_model_id: int | None


class KnowledgeStatusService:
    """只管理正式知识状态；不修改历史版本、不直接访问外部向量索引。"""

    def __init__(self, connection: sqlite3.Connection):
        """绑定调用方连接；嵌套调用使用保存点，不提交调用方外层事务。"""
        self.connection = connection

    def _get(self, knowledge_id: int) -> KnowledgeState:
        """读取状态快照，拒绝不存在或当前版本缺失、归属错误的正式知识。"""
        row = self.connection.execute(
            "SELECT k.id, k.status, k.current_version_id, k.indexed_version_id, "
            "k.indexed_embedding_model_id, v.knowledge_id FROM knowledge k "
            "LEFT JOIN knowledge_version v ON v.id = k.current_version_id WHERE k.id = ?",
            (knowledge_id,),
        ).fetchone()
        if row is None:
            raise KnowledgeManagementError("知识不存在", context={"knowledge_id": knowledge_id})
        if row[2] is None or row[5] != knowledge_id:
            raise KnowledgeManagementError("当前版本缺失或不属于该知识", context={"knowledge_id": knowledge_id})
        return KnowledgeState(*row[:5])

    def set_status(self, knowledge_id: int, status: int, *, reason: str,
                   operator: str | None = None) -> KnowledgeState:
        """0 启用、1 停用；同状态请求无副作用，状态变化与索引任务、日志整体回滚。"""
        require_id(knowledge_id)
        require_enum(status, (0, 1))
        if not isinstance(reason, str) or not reason.strip():
            raise KnowledgeManagementError("知识启停必须填写原因")
        if operator is not None and not isinstance(operator, str):
            raise KnowledgeManagementError("操作者必须为字符串或空")
        try:
            with atomic(self.connection):
                before = self._get(knowledge_id)
                if before.status == status:
                    return before
                if status == 1:
                    self.connection.execute(
                        "UPDATE knowledge SET status = 1, indexed_version_id = NULL, "
                        "indexed_embedding_model_id = NULL, update_time = datetime('now') WHERE id = ?",
                        (knowledge_id,),
                    )
                else:
                    self.connection.execute(
                        "UPDATE knowledge SET status = 0, update_time = datetime('now') WHERE id = ?",
                        (knowledge_id,),
                    )
                refresh_knowledge(self.connection, knowledge_id)
                self.connection.execute(
                    "INSERT INTO task_process (task_type, knowledge_id, version_id, operation) "
                    "VALUES (1, ?, ?, ?)", (knowledge_id, before.current_version_id, status),
                )
                after = self._get(knowledge_id)
                self.connection.execute(
                    "INSERT INTO change_log (target_type, target_id, old_value, new_value, change_reason, "
                    "operator_id) VALUES (1, ?, ?, ?, ?, ?)",
                    (knowledge_id, json.dumps(asdict(before), ensure_ascii=False),
                     json.dumps(asdict(after), ensure_ascii=False), reason, operator),
                )
                return after
        except sqlite3.Error as exc:
            raise KnowledgeManagementError("知识启停提交失败", context={"knowledge_id": knowledge_id}) from exc
