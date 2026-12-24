from django.urls import path

from . import views

app_name = "console"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("traffic/", views.traffic, name="traffic"),
    path("traffic.json", views.traffic_json, name="traffic_json"),
    path("downloads/users/", views.user_downloads, name="user_downloads"),
    path("alerts/<int:pk>/ack/", views.alert_ack, name="alert_ack"),
    path("alerts/ack-all/", views.alert_ack_all, name="alert_ack_all"),
    path("ip-blocks/", views.ip_blocks, name="ip_blocks"),
    path("ip-blocks/quick/", views.ip_quick_block, name="ip_quick_block"),
    path("ip-blocks/unblock/", views.ip_unblock_address, name="ip_unblock_address"),
    path("ip-blocks/<int:pk>/delete/", views.ip_unblock, name="ip_unblock"),
    path("users/", views.users, name="users"),
    path("users/<int:pk>/", views.user_detail, name="user_detail"),
    path("users/<int:pk>/action/", views.user_action, name="user_action"),
    path("tokens/", views.tokens, name="tokens"),
    path("tokens/<int:pk>/revoke/", views.token_revoke, name="token_revoke"),
    path("packages/", views.packages, name="packages"),
    path("repositories/", views.repositories, name="repositories"),
    path("repositories/new/", views.repository_edit, name="repository_new"),
    path("repositories/<int:pk>/", views.repository_edit, name="repository_edit"),
    path("storage/", views.storage, name="storage"),
    path("audit/", views.audit, name="audit"),
    path("audit/export.csv", views.audit_export, name="audit_export"),
    path("import/", views.import_packages, name="import"),
    path("import/folder/", views.import_folder, name="import_folder"),
    path("approvals/", views.approvals, name="approvals"),
    path("import/<int:pk>/", views.import_job, name="import_job"),
    path("import/<int:pk>/status/", views.import_job_status, name="import_job_status"),
    path("import/missing/", views.missing, name="missing"),
    path("settings/", views.site_settings, name="settings"),
    path("faq/", views.faq_list, name="faq"),
    path("faq/new/", views.faq_edit, name="faq_new"),
    path("faq/<int:pk>/", views.faq_edit, name="faq_edit"),
    path("health/", views.health, name="health"),
]
