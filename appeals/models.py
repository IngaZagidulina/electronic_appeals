from __future__ import annotations

import hashlib
import os
import uuid
from datetime import timedelta
from difflib import SequenceMatcher

from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError, models, transaction
from django.utils import timezone


# Сколько раз пытаться заново сформировать номер, если параллельный
# запрос успел занять тот же номер (см. Appeal.save()).
_NUMBER_RETRY_ATTEMPTS = 5


def _setting(name: str, default):
    """
    Возвращает параметр бизнес-логики из настроек (settings.py/.env),
    а при его отсутствии — значение по умолчанию.
    """

    return getattr(settings, name, default)


class UserProfile(models.Model):
    """
    Дополнительные данные пользователя и его роль в системе.
    """

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="profile",
        verbose_name="Пользователь",
    )
    middle_name = models.CharField(
        max_length=150,
        blank=True,
        verbose_name="Отчество",
    )
    phone = models.CharField(
        max_length=30,
        blank=True,
        verbose_name="Телефон",
    )
    is_responsible = models.BooleanField(
        default=False,
        verbose_name="Ответственный сотрудник",
    )
    is_admin_user = models.BooleanField(
        default=False,
        verbose_name="Администратор приложения",
    )

    class Meta:
        verbose_name = "Профиль пользователя"
        verbose_name_plural = "Профили пользователей"

    def __str__(self) -> str:
        return self.user.get_full_name() or self.user.username


class Status(models.Model):
    """
    Справочник статусов обращений.
    """

    name = models.CharField(
        max_length=100,
        unique=True,
        verbose_name="Название",
    )
    color = models.CharField(
        max_length=7,
        default="#6c757d",
        verbose_name="Цвет HEX",
        help_text="Например: #198754",
    )
    order = models.PositiveIntegerField(
        default=0,
        verbose_name="Порядок",
    )

    class Meta:
        verbose_name = "Статус"
        verbose_name_plural = "Статусы"
        ordering = ["order", "id"]

    def __str__(self) -> str:
        return self.name


class Appeal(models.Model):
    """
    Электронное обращение.

    Основная бизнес-логика, связанная с номером обращения,
    сроком исполнения и хешем текста, находится непосредственно
    в модели.
    """

    number = models.CharField(
        max_length=30,
        unique=True,
        blank=True,
        verbose_name="Номер",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Дата создания",
    )

    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="Дата изменения",
    )

    due_date = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Срок исполнения",
    )

    last_name = models.CharField(
        max_length=150,
        verbose_name="Фамилия",
    )

    first_name = models.CharField(
        max_length=150,
        verbose_name="Имя",
    )

    middle_name = models.CharField(
        max_length=150,
        blank=True,
        verbose_name="Отчество",
    )

    email = models.EmailField(
        verbose_name="Email",
    )

    phone = models.CharField(
        max_length=30,
        blank=True,
        verbose_name="Телефон",
    )

    subject = models.CharField(
        max_length=255,
        verbose_name="Тема",
    )

    text = models.TextField(
        verbose_name="Текст обращения",
    )

    text_hash = models.CharField(
        max_length=64,
        blank=True,
        db_index=True,
        verbose_name="SHA-256 текста",
    )

    status = models.ForeignKey(
        Status,
        on_delete=models.PROTECT,
        related_name="appeals",
        null=True,
        blank=True,
        verbose_name="Статус",
    )

    assignee = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name="assigned_appeals",
        null=True,
        blank=True,
        verbose_name="Ответственный",
    )

    is_repeated = models.BooleanField(
        default=False,
        verbose_name="Повторное обращение",
        help_text=(
            "Признак выставляется автоматически и требует решения "
            "сотрудника: обращение НЕ отклоняется автоматически."
        ),
    )

    has_profanity = models.BooleanField(
        default=False,
        verbose_name="Обнаружена ненормативная лексика",
        help_text=(
            "Признак выставляется автоматически и требует решения "
            "сотрудника: обращение НЕ отклоняется автоматически."
        ),
    )

    consent_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Согласие на обработку ПДн получено",
    )

    answer_date = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Дата ответа",
    )

    class Meta:
        verbose_name = "Обращение"
        verbose_name_plural = "Обращения"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.number or f"Обращение #{self.pk}"

    @property
    def needs_decision(self) -> bool:
        """
        True, если автоматические проверки нашли признаки, по
        которым сотрудник должен принять решение (ст. 11 59-ФЗ):
        возможная повторность или ненормативная лексика.
        """

        return self.is_repeated or self.has_profanity

    def save(self, *args, **kwargs) -> None:
        """
        Автоматически рассчитывает номер, срок исполнения
        и SHA-256 хеш текста.

        Номер формируется как "количество обращений за день + 1",
        поэтому два одновременных запроса могут получить один и тот
        же номер. Уникальность гарантирует ограничение UNIQUE в БД,
        а здесь при конфликте номер формируется заново — заявитель
        не увидит ошибку сервера.
        """

        is_new = self.pk is None

        if not self.due_date:
            base_date = self.created_at or timezone.now()
            self.due_date = base_date + timedelta(
                days=_setting("APPEAL_DUE_DAYS", 30)
            )

        if self.text:
            self.text_hash = hashlib.sha256(
                self.text.encode("utf-8")
            ).hexdigest()

        if is_new and not self.number:
            # Формирование номера вынесено в единственное место —
            # utils.generate_appeal_number() — чтобы формат номера
            # (и его ежедневный сброс счётчика) не приходилось
            # синхронизировать в двух местах руками.
            from .utils import generate_appeal_number

            self.number = generate_appeal_number()

        if not is_new:
            super().save(*args, **kwargs)
            return

        from .utils import generate_appeal_number

        for attempt in range(_NUMBER_RETRY_ATTEMPTS):
            try:
                with transaction.atomic():
                    super().save(*args, **kwargs)
                return
            except IntegrityError:
                number_taken = (
                    Appeal.objects
                    .filter(number=self.number)
                    .exists()
                )

                if (
                    not number_taken
                    or attempt == _NUMBER_RETRY_ATTEMPTS - 1
                ):
                    raise

                self.pk = None
                self.number = generate_appeal_number()

    def days_left(self) -> int:
        """
        Возвращает количество дней до окончания срока.
        Может возвращать отрицательное значение.
        """

        if not self.due_date:
            return 0

        now = timezone.now()
        difference = self.due_date - now

        return difference.days

    def is_overdue(self) -> bool:
        """
        Возвращает True, если срок исполнения обращения истёк.
        """

        if not self.due_date:
            return False

        return timezone.now() > self.due_date

    def is_repeated_check(self) -> bool:
        """
        Проверяет признак повторного обращения в смысле ч. 5 ст. 11
        Федерального закона № 59-ФЗ: заявителю уже НЕОДНОКРАТНО
        давались ответы по существу на тот же вопрос.

        Поэтому учитываются только предыдущие обращения того же
        заявителя (email), по которым был дан ответ (статус
        «Выполнено» и заполнена дата ответа), поданные в пределах
        REPEATED_WINDOW_DAYS дней и совпадающие по теме (без учёта
        регистра) либо похожие по тексту (SequenceMatcher не ниже
        REPEATED_TEXT_SIMILARITY). Признак выставляется, если таких
        обращений не меньше REPEATED_MIN_ANSWERED.

        Метод только выставляет признак: решение о прекращении
        переписки принимает уполномоченное лицо (см. appeal_change_status).

        Текущее обращение не учитывается.
        """

        if not self.email:
            return False

        window_days = _setting("REPEATED_WINDOW_DAYS", 90)
        min_answered = _setting("REPEATED_MIN_ANSWERED", 2)
        threshold = _setting("REPEATED_TEXT_SIMILARITY", 0.6)

        since = timezone.now() - timedelta(days=window_days)

        query = Appeal.objects.filter(
            email__iexact=self.email.strip(),
            created_at__gte=since,
            status__name="Выполнено",
            answer_date__isnull=False,
        )

        if self.pk:
            query = query.exclude(pk=self.pk)

        subject_normalized = (self.subject or "").strip().casefold()
        text_normalized = (self.text or "").strip().casefold()

        matches = 0

        for other in query.only("subject", "text"):
            other_subject = (other.subject or "").strip().casefold()
            other_text = (other.text or "").strip().casefold()

            same_subject = bool(subject_normalized) and (
                subject_normalized == other_subject
            )

            similar_text = (
                bool(text_normalized)
                and bool(other_text)
                and SequenceMatcher(
                    None,
                    text_normalized,
                    other_text,
                ).ratio() >= threshold
            )

            if same_subject or similar_text:
                matches += 1

            if matches >= min_answered:
                return True

        return False


def attachment_upload_to(instance: "Attachment", filename: str) -> str:
    """
    Путь сохранения вложения.

    Исходное имя файла в пути НЕ используется: файл сохраняется под
    случайным именем (UUID), чтобы адрес нельзя было угадать. Исходное
    имя хранится в поле Attachment.original_filename и показывается
    сотруднику; скачивание выполняется только через представление
    attachment_download с проверкой прав доступа.
    """

    extension = os.path.splitext(filename)[1].lower()
    today = timezone.localdate()

    return (
        f"appeals/{today:%Y/%m/%d}/"
        f"{uuid.uuid4().hex}{extension}"
    )


class Attachment(models.Model):
    """
    Файл, прикреплённый к обращению.
    """

    appeal = models.ForeignKey(
        Appeal,
        on_delete=models.CASCADE,
        related_name="attachments",
        verbose_name="Обращение",
    )

    file = models.FileField(
        upload_to=attachment_upload_to,
        verbose_name="Файл",
    )

    original_filename = models.CharField(
        max_length=255,
        blank=True,
        verbose_name="Исходное имя файла",
    )

    uploaded_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Дата загрузки",
    )

    class Meta:
        verbose_name = "Вложение"
        verbose_name_plural = "Вложения"
        ordering = ["uploaded_at"]

    def __str__(self) -> str:
        return self.file.name

    @property
    def original_name(self) -> str:
        """
        Возвращает исходное имя файла (для отображения в шаблонах).
        Для вложений, загруженных до появления поля original_filename,
        возвращается имя файла без пути.
        """

        return self.original_filename or os.path.basename(self.file.name)


class AppealHistory(models.Model):
    """
    История действий над обращением.
    """

    appeal = models.ForeignKey(
        Appeal,
        on_delete=models.CASCADE,
        related_name="history",
        verbose_name="Обращение",
    )

    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="appeal_history",
        verbose_name="Пользователь",
    )

    status_from = models.ForeignKey(
        Status,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="history_from",
        verbose_name="Предыдущий статус",
    )

    status_to = models.ForeignKey(
        Status,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="history_to",
        verbose_name="Новый статус",
    )

    comment = models.TextField(
        blank=True,
        verbose_name="Комментарий",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Дата",
    )

    class Meta:
        verbose_name = "История обращения"
        verbose_name_plural = "История обращений"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return (
            f"{self.appeal.number} — "
            f"{self.created_at:%d.%m.%Y %H:%M}"
        )


class ReplyTemplate(models.Model):
    """
    Готовый шаблон ответа на типовой вопрос.

    Сотрудник выбирает шаблон в карточке обращения — его текст
    подставляется в поле ответа (на клиенте, через JS) и его
    можно доредактировать перед отправкой. Создаются и
    редактируются шаблоны в админке.
    """

    title = models.CharField(
        max_length=150,
        verbose_name="Название",
        help_text=(
            "Короткое название для выбора в списке, например: "
            "«Стипендия — стандартный ответ»."
        ),
    )

    text = models.TextField(
        verbose_name="Текст шаблона",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Создан",
    )

    class Meta:
        verbose_name = "Шаблон ответа"
        verbose_name_plural = "Шаблоны ответов"
        ordering = ["title"]

    def __str__(self) -> str:
        return self.title