"""6 问答与纠错模块（DESIGN 2.2）：问答引用快照、纠错反馈、知识修正、版本回滚。"""

from intellect.qa.feedback import QaFeedback, QaFeedbackError, QaFeedbackService
from intellect.qa.diagnosis import CitationEvidence, DiagnosisEvidence, QaDiagnosis, QaDiagnosisError, QaDiagnosisService
from intellect.qa.understanding import QuestionUnderstanding, QuestionUnderstandingError, QuestionUnderstandingService

__all__ = [
    "QaFeedback", "QaFeedbackError", "QaFeedbackService",
    "CitationEvidence", "DiagnosisEvidence", "QaDiagnosis", "QaDiagnosisError", "QaDiagnosisService",
    "QuestionUnderstanding", "QuestionUnderstandingError", "QuestionUnderstandingService",
]
