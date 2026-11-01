"""T5.1 内部反馈服务：仅更新反馈字段，保留原回答与实际引用快照。"""

from dataclasses import dataclass
import sqlite3

from intellect.core import error_codes
from intellect.core.errors import IntellectError
from intellect.knowledge._common import atomic


class QaFeedbackError(IntellectError):
    """问答反馈输入、记录查找或数据库操作失败。"""

    code = error_codes.QA_FEEDBACK_FAILED


@dataclass(frozen=True)
class QaFeedback:
    qa_record_id: int
    feedback_status: int
    feedback_type: int | None
    feedback_content: str | None


def _validate_id(qa_record_id: int) -> None:
    """拒绝非正整数记录 ID，避免布尔值或字符串被 SQLite 隐式转换。"""
    if type(qa_record_id) is not int or qa_record_id <= 0:
        raise QaFeedbackError("问答记录 ID 必须为正整数")


class QaFeedbackService:
    """受信任内部调用；不生成纠错建议、不修改知识、不扩展外部权限。"""

    def __init__(self, connection: sqlite3.Connection):
        """绑定调用方数据库连接，嵌套写入沿用保存点且不提交外层事务。"""
        self.connection = connection

    def get(self, qa_record_id: int) -> QaFeedback:
        """读取指定回答的反馈；缺失记录明确报错，不创建虚假问答。"""
        _validate_id(qa_record_id)
        try:
            row = self.connection.execute(
                "SELECT id, feedback_status, feedback_type, feedback_content FROM qa_record WHERE id = ?",
                (qa_record_id,),
            ).fetchone()
        except sqlite3.Error as exc:
            raise QaFeedbackError("反馈读取失败", context={"qa_record_id": qa_record_id}) from exc
        if row is None:
            raise QaFeedbackError("问答记录不存在", context={"qa_record_id": qa_record_id})
        return QaFeedback(*row)

    def update(self, qa_record_id: int, *, feedback_status: int,
               feedback_type: int | None, feedback_content: str | None) -> QaFeedback:
        """原子替换三个反馈字段；状态/类型按设计枚举独立校验，不推断定责或增加组合规则。"""
        _validate_id(qa_record_id)
        if type(feedback_status) is not int or feedback_status not in (0, 1, 2):
            raise QaFeedbackError("反馈状态必须为 0、1 或 2")
        if feedback_type is not None and (type(feedback_type) is not int or feedback_type not in (0, 1, 2, 3)):
            raise QaFeedbackError("反馈类型必须为空或 0、1、2、3")
        if feedback_content is not None and not isinstance(feedback_content, str):
            raise QaFeedbackError("反馈内容必须为文本或空")
        try:
            with atomic(self.connection):
                self.get(qa_record_id)
                self.connection.execute(
                    "UPDATE qa_record SET feedback_status = ?, feedback_type = ?, feedback_content = ? WHERE id = ?",
                    (feedback_status, feedback_type, feedback_content, qa_record_id),
                )
                return self.get(qa_record_id)
        except sqlite3.Error as exc:
            raise QaFeedbackError("反馈更新失败", context={"qa_record_id": qa_record_id}) from exc
