"""3 知识管理模块（DESIGN 2.2）：正式知识、版本、来源关联、分类、别名。"""

from intellect.knowledge._common import KnowledgeManagementError
from intellect.knowledge.aliases import Alias, AliasService
from intellect.knowledge.categories import Category, CategorySeed, CategoryService
from intellect.knowledge.history import KnowledgeHistory, KnowledgeHistoryService, KnowledgeVersion, VersionComparison
from intellect.knowledge.status import KnowledgeState, KnowledgeStatusService
from intellect.knowledge.rollback import KnowledgeRollbackService, RollbackPreview, SupplementSource

__all__ = [
    "Alias", "AliasService", "Category", "CategorySeed", "CategoryService", "KnowledgeManagementError",
    "KnowledgeHistory", "KnowledgeHistoryService", "KnowledgeVersion", "VersionComparison",
    "KnowledgeState", "KnowledgeStatusService",
    "KnowledgeRollbackService", "RollbackPreview", "SupplementSource",
]
