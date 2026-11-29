from automaticgradingagentproject.models.import_issue import ImportIssue
from automaticgradingagentproject.repositories.basedao import BaseRepository


class ImportIssueDao(BaseRepository[ImportIssue]):
    model = ImportIssue
    updatable_fields = {
        "category",
        "reason",
        "student_name",
        "source_name",
        "message",
        "last_seen_at",
        "resolved_at",
    }
