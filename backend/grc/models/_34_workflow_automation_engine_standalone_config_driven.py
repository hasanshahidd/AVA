from ._33_integrations_module_vulnerability_scanner_integration import *  # noqa: F401,F403

# =============================================================================
# 22. Shared bell + legacy SMTP config (the old workflow engine was replaced by modules/workflows)
# =============================================================================

class WorkflowEmailConfiguration(Base):
    """Email configuration for workflow notifications"""
    __tablename__ = "grc_workflow_email_configs"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    config_name = Column(String(255), nullable=False)
    smtp_host = Column(String(255), nullable=False)
    smtp_port = Column(Integer, default=587)
    smtp_username = Column(String(255), nullable=False)
    smtp_password = Column(String(500), nullable=False)  # Should be encrypted in production
    from_email = Column(String(255), nullable=False)
    from_name = Column(String(255), nullable=True)
    use_tls = Column(Boolean, default=True)
    is_active = Column(Boolean, default=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    tenant = relationship("Tenant")

    __table_args__ = (
        UniqueConstraint("tenant_id", "config_name", name="uq_workflow_email_config_tenant_name"),
    )


class WorkflowNotification(Base):
    """In-app notifications for workflow events"""
    __tablename__ = "grc_workflow_notifications"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("grc_users.id"), nullable=False, index=True)
    workflow_instance_id = Column(Integer, nullable=True, index=True)  # legacy engine column, always NULL now
    notification_type = Column(String(50), default="info")  # info, success, warning, error
    subject = Column(String(500), nullable=False)
    message = Column(Text, nullable=False)
    is_read = Column(Boolean, default=False, index=True)
    read_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    tenant = relationship("Tenant")
    user = relationship("GRCUser")

    __table_args__ = (
        Index("ix_workflow_notification_user_read", "user_id", "is_read"),
    )

