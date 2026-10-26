from models.audit.audit_log import AuditLog


class AuditReporter:
    audit_log: AuditLog

    def __init__(self, audit_log: AuditLog):
        self.audit_log = audit_log

    def get_suspicious_operations(self):
        pass

    def get_client_risk_profile(self):
        pass

    def get_error_statistics(self):
        pass
