"""6 问答与纠错模块（DESIGN 2.2）：问答引用快照、纠错反馈、知识修正、版本回滚。"""

from intellect.qa.feedback import QaFeedback, QaFeedbackError, QaFeedbackService

__all__ = ["QaFeedback", "QaFeedbackError", "QaFeedbackService"]
