"""T5.5：完整回滚预览及人工确认后的原子版本写入。"""

from dataclasses import asdict, dataclass
import json
import sqlite3

from intellect.knowledge._common import KnowledgeManagementError, atomic, require_id
from intellect.knowledge.fts import refresh_knowledge
from intellect.knowledge.hashing import knowledge_hash
from intellect.knowledge.history import KnowledgeHistoryService, VersionComparison, _snapshot


@dataclass(frozen=True)
class SupplementSource:
    id: int
    chunk_id: int
    content: str
    location_meta: str | None
    document_id: int
    document_title: str


@dataclass(frozen=True)
class RollbackPreview:
    comparison: VersionComparison
    supplement_sources: tuple[SupplementSource, ...]


class KnowledgeRollbackService:
    """回滚创建完整新版本；仅移除明确选中的补充来源关联，保留全部证据。"""

    def __init__(self, connection: sqlite3.Connection):
        """复用调用方连接，内部保存点支持受保护入口的授权事务。"""
        self.connection = connection

    def preview(self, knowledge_id: int, target_version_id: int) -> RollbackPreview:
        """在同一读快照展示当前、目标全文与全部补充来源，供用户选择保留或移除。"""
        try:
            with _snapshot(self.connection):
                comparison = KnowledgeHistoryService(self.connection).compare(knowledge_id, target_version_id)
                sources = tuple(SupplementSource(*row) for row in self.connection.execute(
                    "SELECT s.id, s.chunk_id, c.content, c.location_meta, d.id, d.title "
                    "FROM knowledge_source s JOIN document_chunk c ON c.id = s.chunk_id "
                    "JOIN source_document d ON d.id = c.source_document_id "
                    "WHERE s.knowledge_id = ? AND s.source_role = 1 ORDER BY s.id", (knowledge_id,),
                ))
                return RollbackPreview(comparison, sources)
        except sqlite3.Error as exc:
            raise KnowledgeManagementError("回滚预览失败", context={"knowledge_id": knowledge_id}) from exc

    def commit(self, knowledge_id: int, target_version_id: int, *, expected_current_version_id: int,
               remove_source_ids: list[int] | tuple[int, ...], reason: str,
               operator: str | None = None) -> VersionComparison:
        """用户确认后调用；核对预览版本，只删除所选补充关联，所有正式变更同事务提交。"""
        require_id(expected_current_version_id)
        if not isinstance(reason, str) or not reason.strip():
            raise KnowledgeManagementError("回滚必须填写原因")
        if operator is not None and not isinstance(operator, str):
            raise KnowledgeManagementError("操作者必须为字符串或空")
        if not isinstance(remove_source_ids, (list, tuple)):
            raise KnowledgeManagementError("须明确提交待移除的补充来源 ID 列表")
        for source_id in remove_source_ids:
            require_id(source_id)
        if len(set(remove_source_ids)) != len(remove_source_ids):
            raise KnowledgeManagementError("补充来源 ID 不得重复")
        try:
            with atomic(self.connection):
                preview = self.preview(knowledge_id, target_version_id)
                comparison = preview.comparison
                if comparison.current.id != expected_current_version_id:
                    raise KnowledgeManagementError("当前版本已变化，请重新预览并确认", context={
                        "knowledge_id": knowledge_id, "expected_version_id": expected_current_version_id,
                        "current_version_id": comparison.current.id,
                    })
                sources = {source.id: source for source in preview.supplement_sources}
                if not set(remove_source_ids).issubset(sources):
                    raise KnowledgeManagementError("待移除来源不存在或不是该知识的补充来源")
                number = self.connection.execute(
                    "SELECT MAX(version_no) + 1 FROM knowledge_version WHERE knowledge_id = ?", (knowledge_id,),
                ).fetchone()[0]
                target = comparison.target
                new_id = self.connection.execute(
                    "INSERT INTO knowledge_version (knowledge_id, version_no, title, content, content_hash, "
                    "change_type, change_reason, created_by) VALUES (?, ?, ?, ?, ?, 3, ?, ?)",
                    (knowledge_id, number, target.title, target.content, knowledge_hash(target.content), reason, operator),
                ).lastrowid
                self.connection.execute(
                    "UPDATE knowledge SET current_version_id = ?, update_time = datetime('now') WHERE id = ?",
                    (new_id, knowledge_id),
                )
                for source_id in remove_source_ids:
                    self.connection.execute(
                        "DELETE FROM knowledge_source WHERE id = ? AND knowledge_id = ? AND source_role = 1",
                        (source_id, knowledge_id),
                    )
                refresh_knowledge(self.connection, knowledge_id)
                self.connection.execute(
                    "INSERT INTO task_process (task_type, knowledge_id, version_id, operation) VALUES (1, ?, ?, 0)",
                    (knowledge_id, new_id),
                )
                before = {"current_version_id": comparison.current.id,
                          "supplement_source_ids": list(sources)}
                after = {"current_version_id": new_id, "target_version_id": target.id,
                         "supplement_source_ids": [sid for sid in sources if sid not in remove_source_ids],
                         "removed_sources": [asdict(sources[sid]) for sid in remove_source_ids]}
                self.connection.execute(
                    "INSERT INTO change_log (target_type, target_id, old_value, new_value, change_reason, "
                    "operator_id) VALUES (1, ?, ?, ?, ?, ?)",
                    (knowledge_id, json.dumps(before, ensure_ascii=False),
                     json.dumps(after, ensure_ascii=False), reason, operator),
                )
                return KnowledgeHistoryService(self.connection).compare(knowledge_id, target_version_id)
        except sqlite3.Error as exc:
            raise KnowledgeManagementError("回滚提交失败", context={"knowledge_id": knowledge_id}) from exc
