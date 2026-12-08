from __future__ import annotations

import csv
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import connection
from django.db.models import Count, Q
from django.http import (
    FileResponse,
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseForbidden,
)
from django.shortcuts import (
    get_object_or_404,
    redirect,
    render,
)
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import activate
from django.views.decorators.http import require_POST

from openpyxl import Workbook

from .forms import (
    AppealFilterForm,
    AppealForm,
    AppealStatusCheckForm,
    ForwardForm,
    ReplyForm,
    ReplyTemplateForm,
    StatusChangeForm,
)
from .models import (
    Appeal,
    AppealHistory,
    Attachment,
    ReplyTemplate,
    Status,
)
from .utils import (
    check_profanity,
    get_days_left_color,
    is_rate_limited,
    send_email_safe,
)


# ============================================================
# Status helper
# ============================================================

# Цвета/порядок продублированы из миграции данных 0002_seed_statuses —
# используются только как defaults на случай, если статус почему-то
# отсутствует в базе (сама миграция уже должна была его создать).
_STATUS_SEED = {
    "Новое": {"color": "#0d6efd", "order": 1},
    "В работе": {"color": "#6f42c1", "order": 2},
    "На уточнении": {"color": "#fd7e14", "order": 3},
    "Выполнено": {"color": "#198754", "order": 4},
    "Отклонено": {"color": "#dc3545", "order": 5},
}


def get_status(name: str) -> Status:
    """
    Возвращает справочный статус по названию.

    Все пять стандартных статусов создаются миграцией данных
    0002_seed_statuses, поэтому обычно это просто чтение из базы.
    get_or_create — только страховка на случай "чистой" тестовой
    базы или ручного удаления статуса администратором.
    """

    status, _ = Status.objects.get_or_create(
        name=name,
        defaults=_STATUS_SEED.get(name, {}),
    )

    return status


# ============================================================
# Access helpers
# ============================================================

def user_can_work_with_appeals(user: User) -> bool:
    """
    Проверяет, имеет ли пользователь доступ к рабочему разделу
    обращений.
    """

    if not user.is_authenticated:
        return False

    if user.is_superuser:
        return True

    profile = getattr(user, "profile", None)

    if profile is None:
        return False

    return (
        profile.is_responsible
        or profile.is_admin_user
    )


def user_is_admin(user: User) -> bool:
    """
    Проверяет права администратора приложения.
    """

    if not user.is_authenticated:
        return False

    if user.is_superuser:
        return True

    profile = getattr(user, "profile", None)

    return bool(
        profile and profile.is_admin_user
    )


def staff_required_view(
    request: HttpRequest,
) -> HttpResponse | None:
    """
    Возвращает ответ с ошибкой доступа, если пользователь
    не является ответственным сотрудником или администратором.
    """

    if not request.user.is_authenticated:
        return redirect("login")

    if not user_can_work_with_appeals(request.user):
        return HttpResponseForbidden(
            "У вас нет доступа к разделу обращений."
        )

    return None


# ============================================================
# Public appeal creation
# ============================================================

def appeal_create(request: HttpRequest) -> HttpResponse:
    """
    Публичная форма создания обращения.

    Обращение ВСЕГДА регистрируется со статусом «Новое». Признаки
    возможной повторности и ненормативной лексики выставляются
    автоматически (is_repeated, has_profanity) и показываются
    сотруднику, но решение об оставлении обращения без ответа по
    существу или о прекращении переписки (ст. 11 Федерального закона
    № 59-ФЗ) принимает уполномоченное лицо, а не программа.
    """

    if request.method == "POST":
        form = AppealForm(
            request.POST,
            request.FILES,
        )

        if form.is_valid() and is_rate_limited(request, "appeal_create"):
            form.add_error(
                None,
                "С вашего адреса отправлено слишком много обращений "
                "за короткое время. Повторите попытку позже.",
            )

        if form.is_valid():
            appeal = form.save(commit=False)

            # Номер и срок рассмотрения рассчитываются в Appeal.save().
            appeal.is_repeated = appeal.is_repeated_check()
            appeal.has_profanity = check_profanity(appeal.text)
            appeal.status = get_status("Новое")
            appeal.consent_at = timezone.now()

            appeal.save()

            # Сохраняем вложения под случайными именами; исходное имя
            # хранится отдельно и показывается только сотрудникам.
            uploaded_files = form.cleaned_data.get(
                "files",
                [],
            )

            for uploaded_file in uploaded_files:
                Attachment.objects.create(
                    appeal=appeal,
                    file=uploaded_file,
                    original_filename=uploaded_file.name[:255],
                )

            flags = []

            if appeal.is_repeated:
                flags.append("возможно повторное обращение")

            if appeal.has_profanity:
                flags.append("обнаружена ненормативная лексика")

            history_comment = "Обращение создано."

            if flags:
                history_comment += (
                    " Требуется решение сотрудника: "
                    + "; ".join(flags)
                    + "."
                )

            AppealHistory.objects.create(
                appeal=appeal,
                user=(
                    request.user
                    if request.user.is_authenticated
                    else None
                ),
                status_from=None,
                status_to=appeal.status,
                comment=history_comment,
            )

            # Уведомляем заявителя о регистрации.
            sent = send_email_safe(
                subject=(
                    f"Обращение {appeal.number} "
                    f"зарегистрировано"
                ),
                message=(
                    f"Здравствуйте, "
                    f"{appeal.last_name} "
                    f"{appeal.first_name}!\n\n"
                    f"Ваше обращение зарегистрировано.\n"
                    f"Номер обращения: "
                    f"{appeal.number}\n"
                    f"Тема: {appeal.subject}\n"
                    f"Срок рассмотрения: до "
                    f"{appeal.due_date:%d.%m.%Y}\n\n"
                    f"Сохраните номер обращения: по нему и адресу "
                    f"электронной почты можно проверить статус."
                ),
                recipient=appeal.email,
            )

            if not sent:
                AppealHistory.objects.create(
                    appeal=appeal,
                    user=None,
                    status_from=appeal.status,
                    status_to=appeal.status,
                    comment=(
                        "Уведомление о регистрации заявителю не "
                        "доставлено (ошибка отправки почты)."
                    ),
                )

            request.session["appeal_number"] = (
                appeal.number
            )

            request.session["appeal_due_date"] = (
                appeal.due_date.strftime("%d.%m.%Y")
            )

            return redirect("appeal_success")

    else:
        form = AppealForm()

    return render(
        request,
        "appeals/create.html",
        {
            "form": form,
            "personal_data_policy_url": getattr(
                settings,
                "PERSONAL_DATA_POLICY_URL",
                "",
            ),
        },
    )


# ============================================================
# Success page
# ============================================================

def appeal_success(
    request: HttpRequest,
) -> HttpResponse:
    """
    Страница успешной регистрации обращения.
    """

    number = request.session.pop(
        "appeal_number",
        None,
    )

    due_date = request.session.pop(
        "appeal_due_date",
        None,
    )

    if not number:
        return redirect("appeal_create")

    return render(
        request,
        "appeals/success.html",
        {
            "number": number,
            "due_date": due_date,
        },
    )


# ============================================================
# Public status check
# ============================================================

def appeal_status_check(
    request: HttpRequest,
) -> HttpResponse:
    """
    Публичная проверка статуса обращения по номеру и email —
    без входа в систему. Показывает только статус и сроки, без
    внутренней истории/комментариев сотрудников.
    """

    form = AppealStatusCheckForm(request.POST or None)

    appeal = None
    not_found = False

    rate_limited = False

    if (
        request.method == "POST"
        and form.is_valid()
        and is_rate_limited(request, "status_check")
    ):
        # Защита от перебора пар «номер + email».
        rate_limited = True

    if request.method == "POST" and form.is_valid() and not rate_limited:
        appeal = (
            Appeal.objects
            .select_related("status")
            .filter(
                number=form.cleaned_data["number"],
                email__iexact=form.cleaned_data["email"],
            )
            .first()
        )

        if appeal is None:
            # Не уточняем, что именно не совпало (номер или
            # email) — чтобы нельзя было угадывать существующие
            # номера обращений перебором.
            not_found = True
        else:
            appeal.days_left_value = appeal.days_left()
            appeal.days_left_color = get_days_left_color(
                appeal.days_left_value
            )

    return render(
        request,
        "appeals/status_check.html",
        {
            "form": form,
            "appeal": appeal,
            "not_found": not_found,
            "rate_limited": rate_limited,
        },
    )


# ============================================================
# Appeal list
# ============================================================

@login_required
def appeal_list(
    request: HttpRequest,
) -> HttpResponse:
    """
    Список обращений с фильтрами и пагинацией.
    """

    access_response = staff_required_view(request)

    if access_response is not None:
        return access_response

    form = AppealFilterForm(request.GET or None)

    appeals = (
        Appeal.objects
        .select_related(
            "status",
            "assignee",
        )
        .prefetch_related("attachments")
        .order_by("-created_at")
    )

    status_selected = None
    search = None
    show_all = False

    if form.is_valid():
        status_selected = form.cleaned_data.get("status")
        assignee = form.cleaned_data.get("assignee")
        date_from = form.cleaned_data.get("date_from")
        date_to = form.cleaned_data.get("date_to")
        search = form.cleaned_data.get("search")
        only_overdue = form.cleaned_data.get(
            "only_overdue"
        )
        # "Показать все" — обычный флажок формы фильтров (как
        # "Только просроченные"), а не отдельная ссылка-переключатель
        # мимо формы: переключается вместе с остальными фильтрами по
        # кнопке "Применить".
        show_all = form.cleaned_data.get("show_all")
        only_needs_decision = form.cleaned_data.get(
            "only_needs_decision"
        )

        if only_needs_decision:
            appeals = appeals.filter(
                Q(is_repeated=True) | Q(has_profanity=True)
            )

        if status_selected:
            appeals = appeals.filter(
                status=status_selected
            )

        if assignee:
            appeals = appeals.filter(
                assignee=assignee
            )

        if date_from:
            appeals = appeals.filter(
                created_at__date__gte=date_from
            )

        if date_to:
            appeals = appeals.filter(
                created_at__date__lte=date_to
            )

        if only_overdue:
            appeals = appeals.filter(
                due_date__lt=timezone.now()
            )

    # По умолчанию скрываем "Выполнено"/"Отклонено" — на первом
    # экране должны быть видны обращения, которые ещё требуют
    # внимания. Показываем всё, если отмечен флажок "Показать все"
    # или сотрудник сам выбрал конкретный статус в фильтре (в этом
    # случае его выбор важнее умолчания).
    if not show_all and not status_selected:
        appeals = appeals.exclude(
            status__name__in=["Выполнено", "Отклонено"]
        )

    if search:
        search_words = search.strip().split()
        search_fields = [
            "number",
            "last_name",
            "first_name",
            "middle_name",
            "email",
            "subject",
            "text",
        ]

        if connection.vendor != "sqlite":
            # PostgreSQL и другие полноценные СУБД корректно сравнивают
            # кириллицу без учёта регистра, поэтому фильтрация идёт на
            # стороне базы данных: каждое слово запроса должно
            # встретиться хотя бы в одном поле (поиск по полному ФИО
            # «Иванов Иван» находит обращение, хотя фамилия и имя
            # хранятся в разных полях).
            for word in search_words:
                word_query = Q()

                for field in search_fields:
                    word_query |= Q(**{f"{field}__icontains": word})

                appeals = appeals.filter(word_query)
        else:
            # На SQLite оператор LIKE регистронезависим только для
            # ASCII, поэтому кириллица в другом регистре не находится.
            # Для SQLite (технический пробник, небольшие объёмы)
            # сравнение выполняется в Python через casefold().
            folded_words = [word.casefold() for word in search_words]

            def _matches_search(appeal: Appeal) -> bool:
                haystack = " ".join(
                    getattr(appeal, field) or ""
                    for field in search_fields
                ).casefold()

                return all(
                    word in haystack
                    for word in folded_words
                )

            appeals = [
                appeal
                for appeal in appeals
                if _matches_search(appeal)
            ]

    # Пагинация без дополнительных зависимостей.
    # Paginator одинаково хорошо работает и с QuerySet,
    # и с обычным списком (получается при текстовом поиске выше).
    from django.core.paginator import (
        Paginator,
    )

    paginator = Paginator(
        appeals,
        10,
    )

    page_number = request.GET.get(
        "page",
        1,
    )

    page_obj = paginator.get_page(
        page_number
    )

    for appeal in page_obj:
        appeal.days_left_value = appeal.days_left()
        appeal.days_left_color = get_days_left_color(
            appeal.days_left_value
        )

    return render(
        request,
        "appeals/list.html",
        {
            "form": form,
            "page_obj": page_obj,
            "appeals": page_obj.object_list,
            "show_all": show_all,
        },
    )


# ============================================================
# Appeal detail
# ============================================================

@login_required
def appeal_detail(
    request: HttpRequest,
    pk: int,
) -> HttpResponse:
    """
    Карточка обращения.

    Все действия выполняются отдельными POST URL:
    - изменение статуса;
    - ответ;
    - пересылка.
    """

    access_response = staff_required_view(request)

    if access_response is not None:
        return access_response

    appeal = get_object_or_404(
        Appeal.objects.select_related(
            "status",
            "assignee",
        ),
        pk=pk,
    )

    # Просмотр карточки статус НЕ меняет: обращение принимается в
    # работу явным действием «Взять в работу» (appeal_take) или
    # пересылкой конкретному сотруднику (appeal_forward) — так у
    # обращения в статусе «В работе» всегда есть ответственный.
    appeal.days_left_value = appeal.days_left()
    appeal.days_left_color = get_days_left_color(
        appeal.days_left_value
    )

    status_form = StatusChangeForm()
    # Поле "signature" заполняется подписью по умолчанию — сотрудник
    # видит и может поменять её, только "развернув" окно ответа
    # (см. detail.html/extra_js), но само значение уже готово, если
    # он этого не сделает.
    reply_form = ReplyForm(
        initial={
            "signature": settings.DEFAULT_REPLY_SIGNATURE,
        }
    )
    forward_form = ForwardForm()

    history = (
        appeal.history
        .select_related(
            "user",
            "status_from",
            "status_to",
        )
        .order_by("-created_at")
    )

    # Готовые шаблоны ответов — подставляются в поле ответа
    # на клиенте (JS), см. detail.html.
    reply_templates = ReplyTemplate.objects.all()

    return render(
        request,
        "appeals/detail.html",
        {
            "appeal": appeal,
            "status_form": status_form,
            "reply_form": reply_form,
            "forward_form": forward_form,
            "history": history,
            "reply_templates": reply_templates,
        },
    )


# ============================================================
# Reply
# ============================================================

@login_required
@require_POST
def appeal_reply(
    request: HttpRequest,
    pk: int,
) -> HttpResponse:
    """
    Отправляет ответ заявителю и сохраняет действие
    в истории обращения.
    """

    access_response = staff_required_view(request)

    if access_response is not None:
        return access_response

    appeal = get_object_or_404(
        Appeal,
        pk=pk,
    )

    form = ReplyForm(request.POST)

    if not form.is_valid():
        for error in form.errors.values():
            messages.error(
                request,
                error.as_text(),
            )

        return redirect(
            "appeal_detail",
            pk=appeal.pk,
        )

    reply_text = form.cleaned_data["text"]

    # Подпись редактируется в "развёрнутом" окне ответа (ReplyForm.
    # signature) — если сотрудник её очистил или вообще не трогал
    # (свёрнутое окно её просто не отправляет), используем подпись
    # по умолчанию из настроек, чтобы письмо не осталось без подписи.
    signature = (
        form.cleaned_data.get("signature")
        or settings.DEFAULT_REPLY_SIGNATURE
    )

    sent = send_email_safe(
        subject=(
            f"Ответ по обращению "
            f"{appeal.number}"
        ),
        message=(
            f"Здравствуйте, "
            f"{appeal.last_name} "
            f"{appeal.first_name}!\n\n"
            f"Ответ на ваше обращение "
            f"{appeal.number}:\n\n"
            f"{reply_text}\n\n"
            f"{signature}"
        ),
        recipient=appeal.email,
    )

    # Автоматическая смена статуса: отправка ответа заявителю
    # переводит обращение в "Выполнено" — независимо от того, в
    # каком статусе оно было (даже если ответили на уже отклонённое
    # или уточняемое обращение). Запоминаем прежний статус до
    # изменения — он нужен для записи в истории.
    old_status = appeal.status

    if sent:
        # Обращение считается рассмотренным только после того, как
        # ответ действительно отправлен заявителю.
        appeal.status = get_status("Выполнено")
        appeal.answer_date = timezone.now()

        if appeal.assignee is None:
            appeal.assignee = request.user

        appeal.save(
            update_fields=[
                "status",
                "answer_date",
                "assignee",
                "updated_at",
            ]
        )

    # Текст записи в истории должен отражать реальный результат
    # отправки, а не всегда утверждать, что письмо ушло — иначе
    # сотрудник видит в истории "отправлен ответ" даже тогда, когда
    # заявитель на самом деле ничего не получил.
    if sent:
        history_comment = (
            "Отправлен ответ заявителю.\n\n"
            f"{reply_text}"
        )
    else:
        history_comment = (
            "Ответ НЕ доставлен заявителю (ошибка отправки "
            "почты); статус обращения не изменён, ответ нужно "
            "отправить повторно.\n\n"
            f"{reply_text}"
        )

    AppealHistory.objects.create(
        appeal=appeal,
        user=request.user,
        status_from=old_status,
        status_to=appeal.status,
        comment=history_comment,
    )

    if sent:
        messages.success(
            request,
            "Ответ успешно отправлен.",
        )
    else:
        messages.warning(
            request,
            "Письмо заявителю отправить не удалось, поэтому "
            "обращение не закрыто. Текст ответа сохранён в "
            "истории — отправьте его повторно.",
        )

    return redirect(
        "appeal_detail",
        pk=appeal.pk,
    )


# ============================================================
# Forward
# ============================================================

@login_required
@require_POST
def appeal_forward(
    request: HttpRequest,
    pk: int,
) -> HttpResponse:
    """
    Пересылает обращение ответственному сотруднику.
    """

    access_response = staff_required_view(request)

    if access_response is not None:
        return access_response

    appeal = get_object_or_404(
        Appeal,
        pk=pk,
    )

    form = ForwardForm(request.POST)

    if not form.is_valid():
        for error in form.errors.values():
            messages.error(
                request,
                error.as_text(),
            )

        return redirect(
            "appeal_detail",
            pk=appeal.pk,
        )

    assignee = form.cleaned_data["assignee"]
    comment = form.cleaned_data["comment"]

    old_status = appeal.status
    appeal.assignee = assignee

    # Назначение исполнителя означает принятие «нового» обращения
    # в работу.
    if appeal.status and appeal.status.name == "Новое":
        appeal.status = get_status("В работе")

    appeal.save(
        update_fields=[
            "assignee",
            "status",
            "updated_at",
        ]
    )

    full_name = (
        assignee.get_full_name()
        or assignee.username
    )

    message_text = (
        f"Вам направлено обращение "
        f"{appeal.number}.\n\n"
        f"Заявитель: "
        f"{appeal.last_name} "
        f"{appeal.first_name} "
        f"{appeal.middle_name}\n"
        f"Email: {appeal.email}\n"
        f"Телефон: {appeal.phone or 'не указан'}\n"
        f"Тема: {appeal.subject}\n\n"
        f"Текст обращения:\n"
        f"{appeal.text}\n\n"
    )

    if comment:
        message_text += (
            f"Комментарий:\n{comment}\n"
        )

    sent = send_email_safe(
        subject=(
            f"Вам направлено обращение "
            f"{appeal.number}"
        ),
        message=message_text,
        recipient=assignee.email,
    )

    AppealHistory.objects.create(
        appeal=appeal,
        user=request.user,
        status_from=old_status,
        status_to=appeal.status,
        comment=(
            f"Обращение направлено сотруднику "
            f"{full_name}."
            + (
                f"\nКомментарий: {comment}"
                if comment
                else ""
            )
            + (
                ""
                if sent
                else "\nУведомление сотруднику не доставлено "
                "(ошибка отправки почты)."
            )
        ),
    )

    if sent:
        messages.success(
            request,
            "Обращение направлено сотруднику.",
        )
    else:
        messages.warning(
            request,
            "Ответственный назначен, "
            "но письмо отправить не удалось.",
        )

    return redirect(
        "appeal_detail",
        pk=appeal.pk,
    )


# ============================================================
# Change status
# ============================================================

@login_required
@require_POST
def appeal_change_status(
    request: HttpRequest,
    pk: int,
) -> HttpResponse:
    """
    Изменяет статус обращения вручную.

    Сотрудник может установить любой статус. Именно здесь
    принимается решение об отклонении обращения (в том числе по
    признакам повторности или ненормативной лексики, ст. 11
    59-ФЗ): для «Выполнено» и «Отклонено» обязателен комментарий,
    который направляется заявителю. «На уточнении» ставится только
    вручную.
    """

    access_response = staff_required_view(request)

    if access_response is not None:
        return access_response

    appeal = get_object_or_404(
        Appeal,
        pk=pk,
    )

    form = StatusChangeForm(request.POST)

    if not form.is_valid():
        for error in form.errors.values():
            messages.error(
                request,
                error.as_text(),
            )

        return redirect(
            "appeal_detail",
            pk=appeal.pk,
        )

    new_status = form.cleaned_data["status"]
    comment = form.cleaned_data["comment"]

    old_status = appeal.status

    if old_status == new_status:
        messages.info(
            request,
            "Выбранный статус уже установлен.",
        )

        return redirect(
            "appeal_detail",
            pk=appeal.pk,
        )

    # Уведомляем заявителя о новом статусе. Для «Выполнено» и
    # «Отклонено» комментарий обязателен (StatusChangeForm) — это
    # мотивированное решение, которое получает заявитель.
    sent = send_email_safe(
        subject=(
            f"Изменение статуса обращения "
            f"{appeal.number}"
        ),
        message=(
            f"Здравствуйте, "
            f"{appeal.last_name} "
            f"{appeal.first_name}!\n\n"
            f"Статус вашего обращения "
            f"{appeal.number} изменён.\n\n"
            f"Новый статус: {new_status.name}\n"
            f"Дата изменения: "
            f"{timezone.localtime():%d.%m.%Y %H:%M}\n"
            + (
                f"\nКомментарий:\n{comment}\n"
                if comment
                else ""
            )
        ),
        recipient=appeal.email,
    )

    appeal.status = new_status

    if new_status.name == "В работе" and appeal.assignee is None:
        appeal.assignee = request.user

    # Дата ответа фиксируется только тогда, когда заявителю
    # действительно доставлено решение по обращению (итоговый статус
    # с обязательным комментарием). Ручная смена статуса без
    # доставленного сообщения не считается ответом — иначе
    # искажается показатель «без ответа» в аналитике.
    if (
        sent
        and appeal.answer_date is None
        and new_status.name in {"Выполнено", "Отклонено"}
    ):
        appeal.answer_date = timezone.now()

    appeal.save()

    history_comment = comment

    if not sent:
        history_comment = (
            (comment + "\n\n" if comment else "")
            + "Уведомление заявителю о смене статуса не доставлено "
            "(ошибка отправки почты)."
        )

    AppealHistory.objects.create(
        appeal=appeal,
        user=request.user,
        status_from=old_status,
        status_to=new_status,
        comment=history_comment,
    )

    if sent:
        messages.success(
            request,
            "Статус обращения изменён, заявитель уведомлён.",
        )
    else:
        messages.warning(
            request,
            "Статус изменён, но уведомление заявителю отправить "
            "не удалось. Факт недоставки записан в истории.",
        )

    return redirect(
        "appeal_detail",
        pk=appeal.pk,
    )


# ============================================================
# Take into work
# ============================================================

@login_required
@require_POST
def appeal_take(
    request: HttpRequest,
    pk: int,
) -> HttpResponse:
    """
    Принимает обращение в работу: текущий сотрудник становится
    ответственным, статус «Новое» меняется на «В работе».

    Раньше статус менялся автоматически при открытии карточки, из-за
    чего случайный просмотр «забирал» обращение, а у обращения «В
    работе» могло не быть ответственного. Теперь это явное действие.
    """

    access_response = staff_required_view(request)

    if access_response is not None:
        return access_response

    appeal = get_object_or_404(
        Appeal.objects.select_related("status"),
        pk=pk,
    )

    old_status = appeal.status
    appeal.assignee = request.user

    if appeal.status is None or appeal.status.name == "Новое":
        appeal.status = get_status("В работе")

    appeal.save(
        update_fields=[
            "assignee",
            "status",
            "updated_at",
        ]
    )

    AppealHistory.objects.create(
        appeal=appeal,
        user=request.user,
        status_from=old_status,
        status_to=appeal.status,
        comment="Обращение принято в работу.",
    )

    messages.success(
        request,
        "Обращение принято в работу, вы назначены ответственным.",
    )

    return redirect(
        "appeal_detail",
        pk=appeal.pk,
    )


# ============================================================
# Attachment download
# ============================================================

@login_required
def attachment_download(
    request: HttpRequest,
    pk: int,
) -> HttpResponse:
    """
    Отдаёт файл вложения только ответственным сотрудникам.

    Вложения могут содержать персональные данные (справки,
    медицинские документы), поэтому они не раздаются веб-сервером
    напрямую по MEDIA_URL: доступ к ним возможен только через это
    представление с проверкой прав.
    """

    access_response = staff_required_view(request)

    if access_response is not None:
        return access_response

    attachment = get_object_or_404(
        Attachment,
        pk=pk,
    )

    try:
        handle = attachment.file.open("rb")
    except (FileNotFoundError, ValueError):
        raise Http404("Файл вложения не найден.")

    return FileResponse(
        handle,
        as_attachment=True,
        filename=attachment.original_name,
    )


# ============================================================
# Reply templates
# ============================================================
#
# Раньше шаблоны ответов создавались и редактировались только
# через Django admin — туда нужен флаг is_staff, которого у обычных
# ответственных сотрудников обычно нет (см. README про разницу
# между is_staff и is_responsible/is_admin_user). Эти четыре
# вьюхи дают ту же возможность прямо на сайте, за тем же самым
# staff_required_view, что и остальной рабочий кабинет — то есть
# без входа в /admin/ и без отдельной роли администратора.

@login_required
def reply_template_list(
    request: HttpRequest,
) -> HttpResponse:
    """
    Список шаблонов ответов.
    """

    access_response = staff_required_view(request)

    if access_response is not None:
        return access_response

    templates = ReplyTemplate.objects.all()

    return render(
        request,
        "appeals/template_list.html",
        {
            "templates": templates,
        },
    )


@login_required
def reply_template_create(
    request: HttpRequest,
) -> HttpResponse:
    """
    Создание нового шаблона ответа.
    """

    access_response = staff_required_view(request)

    if access_response is not None:
        return access_response

    if request.method == "POST":
        form = ReplyTemplateForm(request.POST)

        if form.is_valid():
            form.save()

            messages.success(
                request,
                "Шаблон ответа создан.",
            )

            return redirect("reply_template_list")
    else:
        form = ReplyTemplateForm()

    return render(
        request,
        "appeals/template_form.html",
        {
            "form": form,
            "is_create": True,
        },
    )


@login_required
def reply_template_edit(
    request: HttpRequest,
    pk: int,
) -> HttpResponse:
    """
    Редактирование существующего шаблона ответа.
    """

    access_response = staff_required_view(request)

    if access_response is not None:
        return access_response

    template = get_object_or_404(
        ReplyTemplate,
        pk=pk,
    )

    if request.method == "POST":
        form = ReplyTemplateForm(
            request.POST,
            instance=template,
        )

        if form.is_valid():
            form.save()

            messages.success(
                request,
                "Шаблон ответа обновлён.",
            )

            return redirect("reply_template_list")
    else:
        form = ReplyTemplateForm(instance=template)

    return render(
        request,
        "appeals/template_form.html",
        {
            "form": form,
            "is_create": False,
            "template_obj": template,
        },
    )


@login_required
@require_POST
def reply_template_delete(
    request: HttpRequest,
    pk: int,
) -> HttpResponse:
    """
    Удаление шаблона ответа.

    Только POST (см. @require_POST) — удаление не должно происходить
    по обычной ссылке (GET), иначе, например, предзагрузка страницы
    браузером или бот-краулер могли бы случайно удалить шаблон.
    Подтверждение перед отправкой формы — на стороне шаблона
    (template_list.html, обычный confirm() в браузере).
    """

    access_response = staff_required_view(request)

    if access_response is not None:
        return access_response

    template = get_object_or_404(
        ReplyTemplate,
        pk=pk,
    )

    template.delete()

    messages.success(
        request,
        "Шаблон ответа удалён.",
    )

    return redirect("reply_template_list")


# ============================================================
# Analytics
# ============================================================

@login_required
def analytics(
    request: HttpRequest,
) -> HttpResponse:
    """
    Аналитика по обращениям и экспорт данных.
    """

    access_response = staff_required_view(request)

    if access_response is not None:
        return access_response

    appeals = Appeal.objects.select_related(
        "status",
        "assignee",
    )

    total_count = appeals.count()

    completed_count = appeals.filter(
        status__name="Выполнено"
    ).count()

    rejected_count = appeals.filter(
        status__name="Отклонено"
    ).count()

    overdue_count = appeals.filter(
        due_date__lt=timezone.now()
    ).exclude(
        status__name__in=[
            "Выполнено",
            "Отклонено",
        ]
    ).count()

    repeated_count = appeals.filter(
        is_repeated=True
    ).count()

    unanswered_count = appeals.filter(
        answer_date__isnull=True
    ).count()

    # Обращения с признаками повторности или ненормативной лексики,
    # по которым сотрудник ещё не принял решение.
    needs_decision_count = appeals.filter(
        Q(is_repeated=True) | Q(has_profanity=True)
    ).exclude(
        status__name__in=[
            "Выполнено",
            "Отклонено",
        ]
    ).count()

    # --------------------------------------------------------
    # Статистика по статусам
    # --------------------------------------------------------

    status_stats = list(
        appeals
        .values(
            "status__name",
            "status__color",
        )
        .annotate(
            count=Count("id")
        )
        .order_by(
            "status__order",
            "status__name",
        )
    )

    status_labels = [
        item["status__name"] or "Без статуса"
        for item in status_stats
    ]

    status_values = [
        item["count"]
        for item in status_stats
    ]

    status_colors = [
        item["status__color"] or "#6c757d"
        for item in status_stats
    ]

    # --------------------------------------------------------
    # Статистика по ответственным
    # --------------------------------------------------------

    assignee_stats = list(
        appeals
        .values(
            "assignee__username",
            "assignee__first_name",
            "assignee__last_name",
        )
        .annotate(
            count=Count("id")
        )
        .order_by("-count")
    )

    assignee_labels = []

    for item in assignee_stats:
        if item["assignee__username"]:
            name = (
                f"{item['assignee__last_name']} "
                f"{item['assignee__first_name']}"
            ).strip()

            if not name:
                name = item["assignee__username"]
        else:
            name = "Не назначен"

        assignee_labels.append(name)

    assignee_values = [
        item["count"]
        for item in assignee_stats
    ]

    # --------------------------------------------------------
    # Экспорт CSV
    # --------------------------------------------------------

    export_type = request.GET.get("export")

    if export_type == "csv":
        response = HttpResponse(
            content_type="text/csv; charset=utf-8",
        )

        response["Content-Disposition"] = (
            'attachment; filename="appeals.csv"'
        )

        # BOM для корректного открытия UTF-8
        # в Microsoft Excel.
        response.write("\ufeff")

        writer = csv.writer(response)

        writer.writerow(
            [
                "Номер",
                "Дата создания",
                "ФИО",
                "Email",
                "Телефон",
                "Тема",
                "Статус",
                "Ответственный",
                "Срок",
                "Дней осталось",
                "Просрочено",
                "Повторное",
                "Ненормативная лексика",
                "Дата ответа",
            ]
        )

        for appeal in appeals.order_by(
            "-created_at"
        ):
            assignee_name = ""

            if appeal.assignee:
                assignee_name = (
                    appeal.assignee.get_full_name()
                    or appeal.assignee.username
                )

            writer.writerow(
                [
                    appeal.number,
                    timezone.localtime(
                        appeal.created_at
                    ).strftime(
                        "%d.%m.%Y %H:%M"
                    ),
                    (
                        f"{appeal.last_name} "
                        f"{appeal.first_name} "
                        f"{appeal.middle_name}"
                    ),
                    appeal.email,
                    appeal.phone,
                    appeal.subject,
                    (
                        appeal.status.name
                        if appeal.status
                        else ""
                    ),
                    assignee_name,
                    (
                        timezone.localtime(
                            appeal.due_date
                        ).strftime("%d.%m.%Y")
                        if appeal.due_date
                        else ""
                    ),
                    appeal.days_left(),
                    "Да" if appeal.is_overdue()
                    else "Нет",
                    "Да" if appeal.is_repeated
                    else "Нет",
                    "Да" if appeal.has_profanity
                    else "Нет",
                    (
                        timezone.localtime(
                            appeal.answer_date
                        ).strftime(
                            "%d.%m.%Y %H:%M"
                        )
                        if appeal.answer_date
                        else ""
                    ),
                ]
            )

        return response

    # --------------------------------------------------------
    # Экспорт XLSX
    # --------------------------------------------------------

    if export_type == "xlsx":
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "Обращения"

        worksheet.append(
            [
                "Номер",
                "Дата создания",
                "ФИО",
                "Email",
                "Телефон",
                "Тема",
                "Статус",
                "Ответственный",
                "Срок",
                "Дней осталось",
                "Просрочено",
                "Повторное",
                "Ненормативная лексика",
                "Дата ответа",
            ]
        )

        for appeal in appeals.order_by(
            "-created_at"
        ):
            assignee_name = ""

            if appeal.assignee:
                assignee_name = (
                    appeal.assignee.get_full_name()
                    or appeal.assignee.username
                )

            worksheet.append(
                [
                    appeal.number,
                    timezone.localtime(
                        appeal.created_at
                    ).strftime(
                        "%d.%m.%Y %H:%M"
                    ),
                    (
                        f"{appeal.last_name} "
                        f"{appeal.first_name} "
                        f"{appeal.middle_name}"
                    ),
                    appeal.email,
                    appeal.phone,
                    appeal.subject,
                    (
                        appeal.status.name
                        if appeal.status
                        else ""
                    ),
                    assignee_name,
                    (
                        timezone.localtime(
                            appeal.due_date
                        ).strftime("%d.%m.%Y")
                        if appeal.due_date
                        else ""
                    ),
                    appeal.days_left(),
                    "Да" if appeal.is_overdue()
                    else "Нет",
                    "Да" if appeal.is_repeated
                    else "Нет",
                    "Да" if appeal.has_profanity
                    else "Нет",
                    (
                        timezone.localtime(
                            appeal.answer_date
                        ).strftime(
                            "%d.%m.%Y %H:%M"
                        )
                        if appeal.answer_date
                        else ""
                    ),
                ]
            )

        # Ширина колонок.
        widths = {
            "A": 24,
            "B": 20,
            "C": 35,
            "D": 30,
            "E": 20,
            "F": 40,
            "G": 20,
            "H": 30,
            "I": 15,
            "J": 15,
            "K": 15,
            "L": 15,
            "M": 20,
        }

        for column, width in widths.items():
            worksheet.column_dimensions[
                column
            ].width = width

        response = HttpResponse(
            content_type=(
                "application/vnd.openxmlformats-"
                "officedocument.spreadsheetml.sheet"
            ),
        )

        response[
            "Content-Disposition"
        ] = (
            'attachment; filename="appeals.xlsx"'
        )

        workbook.save(response)

        return response

    # --------------------------------------------------------
    # Render analytics
    # --------------------------------------------------------

    return render(
        request,
        "appeals/analytics.html",
        {
            "total_count": total_count,
            "completed_count": completed_count,
            "rejected_count": rejected_count,
            "overdue_count": overdue_count,
            "repeated_count": repeated_count,
            "needs_decision_count": needs_decision_count,
            "unanswered_count": unanswered_count,
            "status_stats": status_stats,
            "assignee_stats": assignee_stats,
            "status_labels": status_labels,
            "status_values": status_values,
            "status_colors": status_colors,
            "assignee_labels": assignee_labels,
            "assignee_values": assignee_values,
        },
    )


# ============================================================
# Language
# ============================================================

# Ключ сессии, который читает LocaleMiddleware. Это стабильное
# внутреннее имя Django (совпадает с django.utils.translation.trans_real.
# LANGUAGE_SESSION_KEY), но сам модуль trans_real не является публичным
# API, поэтому значение просто продублировано здесь константой.
_LANGUAGE_SESSION_KEY = "django_language"


def set_language(
    request: HttpRequest,
    lang: str,
) -> HttpResponse:
    """
    Переключает язык интерфейса.

    Сохраняет выбор и в сессии, и в куке — так же, как это делает
    встроенный django.views.i18n.set_language — чтобы LocaleMiddleware
    гарантированно подхватил его на следующем запросе независимо от
    того, что он проверяет раньше.
    """

    available_languages = {
        "ru",
        "en",
    }

    if lang not in available_languages:
        lang = "ru"

    activate(lang)

    # Возвращаемся на страницу, с которой пришёл пользователь, но только
    # если это адрес нашего же сайта: иначе заголовок Referer можно
    # использовать для открытого перенаправления на чужой сайт.
    next_url = request.META.get("HTTP_REFERER", "/")

    if not url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        next_url = "/"

    response = redirect(next_url)

    if hasattr(request, "session"):
        request.session[_LANGUAGE_SESSION_KEY] = lang

    # LANGUAGE_COOKIE_NAME — единственная по-настоящему документированная
    # настройка из этой группы; остальные необязательные атрибуты куки
    # (age/path/secure/...) оставляем на разумных значениях по умолчанию
    # самого set_cookie(), чтобы не зависеть от менее стабильных имён.
    response.set_cookie(
        getattr(settings, "LANGUAGE_COOKIE_NAME", "django_language"),
        lang,
    )

    return response