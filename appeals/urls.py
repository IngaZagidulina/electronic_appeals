from django.urls import path

from . import views


# Маршруты обращений. Публичные (без входа в систему) — создание,
# страница успеха и проверка статуса — идут первыми и обязательно
# ДО "appeals/<int:pk>/", иначе Django попытался бы разобрать,
# например, "status" из "appeals/status/" как pk и получил бы 404.
urlpatterns = [
    path(
        "appeals/create/",
        views.appeal_create,
        name="appeal_create",
    ),
    path(
        "appeals/success/",
        views.appeal_success,
        name="appeal_success",
    ),
    path(
        "appeals/status/",
        views.appeal_status_check,
        name="appeal_status_check",
    ),
    # Дальше — рабочий кабинет сотрудников (требует входа и роли).
    path(
        "appeals/",
        views.appeal_list,
        name="appeal_list",
    ),
    path(
        "appeals/<int:pk>/",
        views.appeal_detail,
        name="appeal_detail",
    ),
    path(
        "appeals/<int:pk>/reply/",
        views.appeal_reply,
        name="appeal_reply",
    ),
    path(
        "appeals/<int:pk>/forward/",
        views.appeal_forward,
        name="appeal_forward",
    ),
    path(
        "appeals/<int:pk>/status/",
        views.appeal_change_status,
        name="appeal_change_status",
    ),
    path(
        "appeals/<int:pk>/take/",
        views.appeal_take,
        name="appeal_take",
    ),
    # Вложения отдаются только через проверку прав (не по MEDIA_URL).
    path(
        "appeals/attachments/<int:pk>/",
        views.attachment_download,
        name="attachment_download",
    ),
    # Шаблоны ответов — управляются прямо на сайте (без Django
    # admin), доступны той же роли, что и остальной рабочий кабинет.
    path(
        "appeals/templates/",
        views.reply_template_list,
        name="reply_template_list",
    ),
    path(
        "appeals/templates/create/",
        views.reply_template_create,
        name="reply_template_create",
    ),
    path(
        "appeals/templates/<int:pk>/edit/",
        views.reply_template_edit,
        name="reply_template_edit",
    ),
    path(
        "appeals/templates/<int:pk>/delete/",
        views.reply_template_delete,
        name="reply_template_delete",
    ),
    path(
        "analytics/",
        views.analytics,
        name="analytics",
    ),
    path(
        "lang/<str:lang>/",
        views.set_language,
        name="set_language",
    ),
]