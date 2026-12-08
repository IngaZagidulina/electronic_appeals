from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Any

from django import forms
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import Appeal, ReplyTemplate, Status
from .utils import check_profanity, hash_text
from django.conf import settings


class MultipleFileInput(forms.ClearableFileInput):
    """
    Поле загрузки нескольких файлов.
    """

    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """
    FileField, принимающий несколько файлов.
    """

    widget = MultipleFileInput

    def clean(self, data: Any, initial: Any = None) -> Any:
        single_file_clean = super().clean

        if not data:
            return []

        if isinstance(data, (list, tuple)):
            return [
                single_file_clean(file, initial)
                for file in data
            ]

        return [single_file_clean(data, initial)]


class AppealForm(forms.ModelForm):
    """
    Форма публичной подачи обращения.
    """

    files = MultipleFileField(
        required=False,
        label="Прикрепить файлы",
        help_text=(
            "Разрешены PDF, DOC, DOCX, TXT, JPG, JPEG и PNG. "
            "Максимальный размер одного файла — 5 МБ."
        ),
    )

    # Согласие на обработку персональных данных (ст. 9 152-ФЗ).
    # Без отметки форма не отправляется; момент согласия сохраняется
    # в Appeal.consent_at (см. appeal_create).
    consent = forms.BooleanField(
        required=True,
        label=(
            "Я даю согласие на обработку моих персональных данных, "
            "указанных в обращении, в целях его рассмотрения"
        ),
        error_messages={
            "required": (
                "Без согласия на обработку персональных данных "
                "обращение не может быть рассмотрено."
            ),
        },
        widget=forms.CheckboxInput(
            attrs={
                "class": "form-check-input",
            }
        ),
    )

    class Meta:
        model = Appeal

        fields = [
            "last_name",
            "first_name",
            "middle_name",
            "email",
            "phone",
            "subject",
            "text",
        ]

        widgets = {
            "last_name": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Фамилия",
                }
            ),
            "first_name": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Имя",
                }
            ),
            "middle_name": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Отчество",
                }
            ),
            "email": forms.EmailInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "example@example.com",
                }
            ),
            "phone": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "+7...",
                }
            ),
            "subject": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Тема обращения",
                }
            ),
            "text": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 8,
                    "placeholder": "Введите текст обращения",
                }
            ),
        }

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)

        self.fields["last_name"].required = True
        self.fields["first_name"].required = True
        self.fields["middle_name"].required = False
        self.fields["email"].required = True
        self.fields["subject"].required = True
        self.fields["text"].required = True

        self.fields["files"].widget.attrs.update(
            {
                "class": "form-control",
                "multiple": True,
            }
        )

        # Подсказка строится из настроек организации, а не задаётся
        # в коде: список расширений и предельный размер меняются в .env.
        extensions = getattr(settings, "ALLOWED_FILE_EXTENSIONS", [])
        max_size = getattr(settings, "MAX_UPLOAD_SIZE", 5 * 1024 * 1024)

        if extensions:
            self.fields["files"].help_text = (
                "Разрешены: "
                + ", ".join(ext.upper() for ext in extensions)
                + ". Максимальный размер одного файла — "
                + f"{max_size / (1024 * 1024):g} МБ."
            )

    def clean_last_name(self) -> str:
        value = self.cleaned_data["last_name"].strip()

        if not value:
            raise forms.ValidationError(
                "Фамилия обязательна."
            )

        return value

    def clean_first_name(self) -> str:
        value = self.cleaned_data["first_name"].strip()

        if not value:
            raise forms.ValidationError(
                "Имя обязательно."
            )

        return value

    def clean_middle_name(self) -> str:
        # Отчество не обязательно (бывает не у всех заявителей).
        return self.cleaned_data["middle_name"].strip()

    def clean_email(self) -> str:
        return self.cleaned_data["email"].strip().lower()

    def clean_subject(self) -> str:
        value = self.cleaned_data["subject"].strip()

        if not value:
            raise forms.ValidationError(
                "Укажите тему обращения."
            )

        return value

    def clean_text(self) -> str:
        text = self.cleaned_data["text"].strip()

        if not text:
            raise forms.ValidationError(
                "Текст обращения не может быть пустым."
            )

        # Ненормативная лексика не блокирует форму: обращение
        # регистрируется как обычно, а в appeal_create() (views.py)
        # ему выставляется признак has_profanity. Решение о том,
        # оставлять ли обращение без ответа по существу (ст. 11
        # 59-ФЗ), принимает сотрудник, а не программа.
        return text

    def clean_files(self) -> list:
        files = self.cleaned_data.get("files", [])

        allowed_extensions = getattr(
            settings,
            "ALLOWED_FILE_EXTENSIONS",
            [
                "pdf",
                "doc",
                "docx",
                "txt",
                "jpg",
                "jpeg",
                "png",
            ],
        )

        max_size = getattr(
            settings,
            "MAX_UPLOAD_SIZE",
            5 * 1024 * 1024,
        )

        for uploaded_file in files:
            extension = os.path.splitext(
                uploaded_file.name
            )[1].lower().lstrip(".")

            if extension not in allowed_extensions:
                raise forms.ValidationError(
                    f"Файл «{uploaded_file.name}» имеет "
                    f"недопустимое расширение."
                )

            if uploaded_file.size > max_size:
                raise forms.ValidationError(
                    f"Файл «{uploaded_file.name}» "
                    f"превышает максимально допустимый размер."
                )

        return files

    def clean(self) -> dict:
        cleaned_data = super().clean()

        text = cleaned_data.get("text")
        email = cleaned_data.get("email")

        if not text or not email:
            return cleaned_data

        # Дубликатом считается ДОСЛОВНЫЙ повтор текста от ТОГО ЖЕ
        # заявителя за последние DUPLICATE_WINDOW_HOURS часов —
        # это защита от случайной повторной отправки (двойной клик,
        # обновление страницы). Одинаковый текст от разных
        # заявителей (например, «Прошу выдать справку об обучении»)
        # дубликатом не является. Повтор того же текста позже окна
        # обрабатывается как обычное обращение и проверяется на
        # повторность по правилам 59-ФЗ (Appeal.is_repeated_check).
        window_hours = getattr(settings, "DUPLICATE_WINDOW_HOURS", 24)
        since = timezone.now() - timedelta(hours=window_hours)

        is_duplicate = Appeal.objects.filter(
            email__iexact=email,
            text_hash=hash_text(text),
            created_at__gte=since,
        ).exists()

        if is_duplicate:
            raise forms.ValidationError(
                "Вы уже отправили обращение с таким текстом. "
                "Не отправляйте одинаковое обращение повторно — "
                "его статус можно проверить по номеру."
            )

        return cleaned_data


class ReplyForm(forms.Form):
    """
    Форма ответа заявителю.

    Поле "signature" скрыто по умолчанию в "развёрнутом" виде окна
    ответа (см. detail.html/extra_js) — как в обычной почте, где
    подпись можно поменять только открыв дополнительные настройки
    письма. Не обязательно: если сотрудник его не трогал (или
    свернул окно обратно), используется подпись по умолчанию из
    настроек (settings.DEFAULT_REPLY_SIGNATURE).
    """

    text = forms.CharField(
        label="Текст ответа",
        min_length=1,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                # Было 8 — сделали поле заметно больше, чтобы
                # длинный ответ (или вставленный шаблон) было
                # видно без прокрутки внутри маленького окна.
                # При "развороте" окна (JS) становится ещё больше.
                "rows": 16,
                "placeholder": "Введите текст ответа",
            }
        ),
    )

    signature = forms.CharField(
        required=False,
        label="Подпись",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": "Подпись в конце письма",
            }
        ),
    )

    def clean_text(self) -> str:
        text = self.cleaned_data["text"].strip()

        if check_profanity(text):
            raise forms.ValidationError(
                "Текст ответа содержит недопустимую лексику."
            )

        return text

    def clean_signature(self) -> str:
        # Пустая подпись — это нормально: appeal_reply() (views.py)
        # в этом случае подставит значение по умолчанию из настроек.
        return self.cleaned_data["signature"].strip()


class ForwardForm(forms.Form):
    """
    Форма пересылки обращения ответственному сотруднику.
    """

    assignee = forms.ModelChoiceField(
        queryset=User.objects.none(),
        label="Ответственный сотрудник",
        empty_label="Выберите сотрудника",
        widget=forms.Select(
            attrs={
                "class": "form-select",
            }
        ),
    )

    comment = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 4,
                "placeholder": "Комментарий для сотрудника",
            }
        ),
    )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)

        self.fields["assignee"].queryset = (
            User.objects
            .filter(profile__is_responsible=True)
            .select_related("profile")
            .order_by("last_name", "first_name", "username")
        )

    def clean_comment(self) -> str:
        return self.cleaned_data["comment"].strip()


class StatusChangeForm(forms.Form):
    """
    Форма изменения статуса обращения.
    """

    status = forms.ModelChoiceField(
        queryset=Status.objects.all(),
        label="Новый статус",
        empty_label="Выберите статус",
        widget=forms.Select(
            attrs={
                "class": "form-select",
            }
        ),
    )

    comment = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 4,
                "placeholder": "Комментарий",
            }
        ),
    )

    # Для этих статусов комментарий обязателен: он отправляется
    # заявителю как мотивированное решение по обращению (для
    # «Отклонено» — основание оставления без ответа по существу
    # или прекращения переписки, ст. 11 59-ФЗ).
    STATUSES_REQUIRING_COMMENT = {"Отклонено", "Выполнено"}

    def clean_comment(self) -> str:
        return self.cleaned_data["comment"].strip()

    def clean(self) -> dict:
        cleaned_data = super().clean()

        status = cleaned_data.get("status")
        comment = cleaned_data.get("comment", "")

        if (
            status is not None
            and status.name in self.STATUSES_REQUIRING_COMMENT
            and not comment
        ):
            self.add_error(
                "comment",
                "Для статуса «"
                f"{status.name}» укажите комментарий — он будет "
                "направлен заявителю как решение по обращению.",
            )

        return cleaned_data


class AppealFilterForm(forms.Form):
    """
    Фильтры списка обращений.
    """

    status = forms.ModelChoiceField(
        queryset=Status.objects.all(),
        required=False,
        label="Статус",
        empty_label="Все статусы",
        widget=forms.Select(
            attrs={
                "class": "form-select",
            }
        ),
    )

    assignee = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=False,
        label="Ответственный",
        empty_label="Все ответственные",
        widget=forms.Select(
            attrs={
                "class": "form-select",
            }
        ),
    )

    date_from = forms.DateField(
        required=False,
        label="Дата с",
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(
            attrs={
                "class": "form-control",
                "type": "date",
            }
        ),
    )

    date_to = forms.DateField(
        required=False,
        label="Дата по",
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(
            attrs={
                "class": "form-control",
                "type": "date",
            }
        ),
    )

    search = forms.CharField(
        required=False,
        label="Поиск",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": (
                    "Номер, ФИО, email, тема..."
                ),
            }
        ),
    )

    only_overdue = forms.BooleanField(
        required=False,
        label="Только просроченные",
        widget=forms.CheckboxInput(
            attrs={
                "class": "form-check-input",
            }
        ),
    )

    # Раньше это была отдельная кнопка-ссылка рядом с "+ Новое
    # обращение" (вне формы фильтров). По просьбе сделали её обычным
    # флажком внутри фильтров — такой же, как "Только просроченные":
    # переключается вместе с остальными фильтрами по кнопке
    # "Применить", а не отдельным кликом с перезагрузкой страницы.
    show_all = forms.BooleanField(
        required=False,
        label="Показать все (включая «Выполнено» и «Отклонено»)",
        widget=forms.CheckboxInput(
            attrs={
                "class": "form-check-input",
            }
        ),
    )

    only_needs_decision = forms.BooleanField(
        required=False,
        label="Только требующие решения (повтор / лексика)",
        widget=forms.CheckboxInput(
            attrs={
                "class": "form-check-input",
            }
        ),
    )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)

        self.fields["assignee"].queryset = (
            User.objects
            .filter(profile__is_responsible=True)
            .select_related("profile")
            .order_by("last_name", "first_name", "username")
        )

    def clean(self) -> dict:
        cleaned_data = super().clean()

        date_from: date | None = cleaned_data.get("date_from")
        date_to: date | None = cleaned_data.get("date_to")

        if date_from and date_to and date_from > date_to:
            raise forms.ValidationError(
                "Начальная дата не может быть позже конечной."
            )

        return cleaned_data


class AppealStatusCheckForm(forms.Form):
    """
    Публичная форма проверки статуса обращения.

    Одного номера обращения недостаточно (он не секрет — виден,
    например, в письме, которое можно переслать кому угодно),
    поэтому дополнительно запрашивается email, указанный при
    подаче — только владелец обращения знает оба значения сразу.
    """

    number = forms.CharField(
        label="Номер обращения",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "0000-00-00-00000",
            }
        ),
    )

    email = forms.EmailField(
        label="Email, указанный при подаче",
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "placeholder": "example@example.com",
            }
        ),
    )

    def clean_number(self) -> str:
        return self.cleaned_data["number"].strip()

    def clean_email(self) -> str:
        return self.cleaned_data["email"].strip().lower()


class ReplyTemplateForm(forms.ModelForm):
    """
    Форма создания/редактирования шаблона ответа.

    Раньше шаблоны можно было создавать и редактировать только
    через Django admin (доступный не всем сотрудникам, а только
    тем, у кого есть флаг is_staff). Эта форма используется в
    представлениях reply_template_create/reply_template_edit
    (views.py), доступных прямо на сайте любому ответственному
    сотруднику наравне с остальными действиями над обращениями —
    без входа в админку и без роли администратора приложения.
    """

    class Meta:
        model = ReplyTemplate

        fields = ["title", "text"]

        widgets = {
            "title": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": (
                        "Например: «Стипендия — стандартный ответ»"
                    ),
                }
            ),
            "text": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 10,
                    "placeholder": "Текст шаблона",
                }
            ),
        }

    def clean_title(self) -> str:
        value = self.cleaned_data["title"].strip()

        if not value:
            raise forms.ValidationError(
                "Название шаблона обязательно."
            )

        return value

    def clean_text(self) -> str:
        value = self.cleaned_data["text"].strip()

        if not value:
            raise forms.ValidationError(
                "Текст шаблона не может быть пустым."
            )

        return value