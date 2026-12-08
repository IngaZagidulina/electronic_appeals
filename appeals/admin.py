from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.models import User

from .models import (
    Appeal,
    AppealHistory,
    Attachment,
    ReplyTemplate,
    Status,
    UserProfile,
)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    """
    Отдельная страница профилей — на практике роль сотрудника
    правится через инлайн UserProfileInline прямо на странице
    пользователя (см. ниже), но страница списка профилей тоже
    остаётся доступной, например для массового поиска по роли.
    """

    list_display = (
        "user",
        "middle_name",
        "phone",
        "is_responsible",
        "is_admin_user",
    )

    list_filter = (
        "is_responsible",
        "is_admin_user",
    )

    search_fields = (
        "user__username",
        "user__first_name",
        "user__last_name",
        "user__email",
        "middle_name",
    )


class UserProfileInline(admin.StackedInline):
    """
    Показывает роль пользователя (UserProfile) прямо на странице
    редактирования пользователя в /admin/auth/user/.

    Раньше "Ответственный сотрудник"/"Администратор приложения"
    можно было включить только на отдельной странице
    /admin/appeals/userprofile/ — это неочевидно и легко перепутать
    со флагом "Статус персонала" (is_staff) на самой странице
    пользователя, который отвечает только за вход в /admin/ и
    никак не даёт доступ к разделу обращений на сайте.
    """

    model = UserProfile
    can_delete = False
    verbose_name_plural = "Роль в системе обращений"

    fields = (
        "middle_name",
        "phone",
        "is_responsible",
        "is_admin_user",
    )


class UserAdmin(DjangoUserAdmin):
    inlines = (UserProfileInline,)

    list_display = DjangoUserAdmin.list_display + (
        "is_responsible_badge",
    )

    def get_inline_instances(self, request, obj=None):
        # UserProfile создаётся автоматически сигналом post_save
        # (appeals/signals.py) в момент сохранения нового User.
        # Если показать инлайн и на форме ДОБАВЛЕНИЯ пользователя,
        # Django попытается создать профиль ещё раз через формсет
        # инлайна и столкнётся с уже существующей записью —
        # IntegrityError на уникальном UserProfile.user. Поэтому
        # инлайн показываем только при редактировании уже
        # существующего пользователя (obj is not None), когда
        # профиль от сигнала уже точно создан.
        if obj is None:
            return []

        return super().get_inline_instances(request, obj)

    @admin.display(
        boolean=True,
        description="Ответственный",
    )
    def is_responsible_badge(self, obj: User) -> bool:
        profile = getattr(obj, "profile", None)

        return bool(profile and profile.is_responsible)


admin.site.unregister(User)
admin.site.register(User, UserAdmin)


@admin.register(Status)
class StatusAdmin(admin.ModelAdmin):
    """
    Справочник статусов обращений. Пять стандартных статусов
    ("Новое", "В работе", "На уточнении", "Выполнено", "Отклонено")
    создаются миграцией данных 0002_seed_statuses — здесь их можно
    только переименовать/перекрасить, при необходимости добавить
    новый. Переходы между статусами (автоматические и ручные)
    описаны в appeals/views.py.
    """

    list_display = (
        "name",
        "color",
        "order",
    )

    list_filter = (
        "color",
    )

    search_fields = (
        "name",
    )

    ordering = (
        "order",
        "id",
    )


@admin.register(Appeal)
class AppealAdmin(admin.ModelAdmin):
    """
    Административный доступ ко всем обращениям (в дополнение к
    рабочему кабинету на сайте /appeals/). Поле "number" и
    служебные даты доступны только для чтения — они формируются
    автоматически в Appeal.save() (models.py) и не должны
    редактироваться руками, чтобы не потерять уникальность номера
    и корректность хеша текста.
    """

    list_display = (
        "number",
        "created_at",
        "last_name",
        "first_name",
        "middle_name",
        "email",
        "subject",
        "status",
        "assignee",
        "is_repeated",
        "has_profanity",
        "answer_date",
        "due_date",
    )

    list_filter = (
        "status",
        "is_repeated",
        "has_profanity",
        "created_at",
        "answer_date",
        "due_date",
    )

    search_fields = (
        "number",
        "last_name",
        "first_name",
        "middle_name",
        "email",
        "phone",
        "subject",
        "text",
    )

    readonly_fields = (
        "number",
        "created_at",
        "updated_at",
        "text_hash",
        "consent_at",
    )

    autocomplete_fields = (
        "assignee",
        "status",
    )

    date_hierarchy = "created_at"


@admin.register(Attachment)
class AttachmentAdmin(admin.ModelAdmin):
    """
    Файлы, прикреплённые к обращениям (загружаются заявителем на
    публичной форме создания обращения).
    """

    list_display = (
        "appeal",
        "original_filename",
        "file",
        "uploaded_at",
    )

    list_filter = (
        "uploaded_at",
    )

    search_fields = (
        "appeal__number",
        "original_filename",
    )


@admin.register(ReplyTemplate)
class ReplyTemplateAdmin(admin.ModelAdmin):
    """
    Шаблоны готовых ответов на типовые вопросы — создаются и
    редактируются здесь, выбираются сотрудником в карточке
    обращения при ответе заявителю (templates/appeals/detail.html).
    """

    list_display = (
        "title",
        "created_at",
    )

    search_fields = (
        "title",
        "text",
    )


@admin.register(AppealHistory)
class AppealHistoryAdmin(admin.ModelAdmin):
    """
    Журнал действий над обращениями — доступен только для чтения
    (все поля в readonly_fields): записи создаются исключительно
    кодом (appeals/views.py) при создании обращения, автоматических
    и ручных сменах статуса, ответе и пересылке, а не руками в
    админке, поэтому редактирование здесь отключено.
    """

    list_display = (
        "appeal",
        "user",
        "status_from",
        "status_to",
        "created_at",
    )

    list_filter = (
        "status_from",
        "status_to",
        "created_at",
    )

    search_fields = (
        "appeal__number",
        "user__username",
        "comment",
    )

    readonly_fields = (
        "appeal",
        "user",
        "status_from",
        "status_to",
        "comment",
        "created_at",
    )