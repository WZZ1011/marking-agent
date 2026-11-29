class RuleNotFound(Exception):
    def __init__(self, rule_id: int):
        self.rule_id = rule_id
        super().__init__(f"Rule {rule_id} not found")

class TopicNotFound(Exception):
    def __init__(self, topic_id: int):
        self.rule_id = topic_id
        super().__init__(f"Topic {topic_id} not found")

class MarkingResultNotFound(Exception):
    def __init__(self, result_id: int):
        self.result_id = result_id
        super().__init__(f"Marking result {result_id} not found")

class StudentOwnedByOtherTeacher(PermissionError):
    """学号已归属其他老师；与磁盘/权限故障区分开，前者是冲突而非系统故障。"""

    def __init__(self, student_id: str):
        self.student_id = student_id
        super().__init__(f"学号 {student_id} 已由其他老师建档")

class StudentNameMismatch(Exception):
    """批量导入时姓名与系统档案不一致；需要老师裁决。"""

    def __init__(self, student_id: str, stored_name: str, incoming_name: str):
        self.student_id = student_id
        self.stored_name = stored_name
        self.incoming_name = incoming_name
        super().__init__(
            f"学号 {student_id} 的姓名与库中记录不一致"
            f"（库中：{stored_name}，本次：{incoming_name}）"
        )

class ImportIssueNotFound(Exception):
    def __init__(self, issue_id: int):
        self.issue_id = issue_id
        super().__init__(f"Import issue {issue_id} not found")