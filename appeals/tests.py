from __future__ import annotations

import shutil
import tempfile
from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (
    Appeal,
    AppealHistory,
    Attachment,
    ReplyTemplate,
    Status,
    UserProfile,
)
from .utils import get_days_left_color


@override_settings(APPEAL_RATE_LIMIT=0)
class AppealTestCase(TestCase):
    """
    Базовый класс тестов. Ограничение частоты запросов (APPEAL_RATE_LIMIT)
    отключено: счётчик хранится в кэше, общем для всех тестов процесса,
    и иначе тесты влияли бы друг на друга. Само ограничение проверяется
    отдельно в RateLimitTests.
    """


def _valid_appeal_payload(**overrides) -> dict:
    payload = {
        "last_name": "Иванов",
        "first_name": "Иван",
        "middle_name": "Иванович",
        "email": "ivanov@example.com",
        "phone": "+79990000000",
        "subject": "Вопрос по стипендии",
        "text": "Прошу разъяснить порядок начисления стипендии.",
        "consent": "on",
    }
    payload.update(overrides)
    return payload


def _status(name: str, order: int = 1) -> Status:
    status, _ = Status.objects.get_or_create(
        name=name,
        defaults={"color": "#6c757d", "order": order},
    )
    return status


def _staff(username: str) -> User:
    user = User.objects.create_user(
        username=username,
        password="Password123!",
    )
    user.profile.is_responsible = True
    user.profile.save()
    return user


def _answered_appeal(email: str, subject: str, text: str) -> Appeal:
    """Предыдущее обращение, на которое уже дан ответ по существу."""
    return Appeal.objects.create(
        last_name="Иванов",
        first_name="Иван",
        email=email,
        subject=subject,
        text=text,
        status=_status("Выполнено", 4),
        answer_date=timezone.now(),
    )


class AppealCreateTests(AppealTestCase):
    """
    Проверка публичной формы подачи обращения.
    """

    def test_create_appeal_success(self):
        response = self.client.post(
            reverse("appeal_create"),
            data=_valid_appeal_payload(),
        )

        self.assertRedirects(response, reverse("appeal_success"))
        self.assertEqual(Appeal.objects.count(), 1)

        appeal = Appeal.objects.first()

        self.assertRegex(appeal.number, r"^\d{4}-\d{2}-\d{2}-\d{5}$")
        self.assertEqual(appeal.status.name, "Новое")
        self.assertIsNotNone(appeal.due_date)
        self.assertTrue(appeal.text_hash)
        self.assertIsNotNone(appeal.consent_at)
        self.assertFalse(appeal.needs_decision)

    def test_consent_required(self):
        payload = _valid_appeal_payload()
        payload.pop("consent")

        response = self.client.post(reverse("appeal_create"), data=payload)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Appeal.objects.count(), 0)
        self.assertIn("consent", response.context["form"].errors)

    def test_duplicate_from_same_applicant_rejected(self):
        self.client.post(reverse("appeal_create"), data=_valid_appeal_payload())

        response = self.client.post(
            reverse("appeal_create"),
            data=_valid_appeal_payload(),
        )

        # Дословный повтор от того же заявителя (двойная отправка)
        # не проходит валидацию.
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Appeal.objects.count(), 1)
        self.assertTrue(response.context["form"].errors)

    def test_same_text_from_different_applicants_allowed(self):
        # Одинаковый текст («Прошу выдать справку») от разных людей
        # дубликатом не является.
        self.client.post(reverse("appeal_create"), data=_valid_appeal_payload())

        response = self.client.post(
            reverse("appeal_create"),
            data=_valid_appeal_payload(email="petrov@example.com"),
        )

        self.assertRedirects(response, reverse("appeal_success"))
        self.assertEqual(Appeal.objects.count(), 2)

    def test_profanity_sets_flag_but_not_rejected(self):
        # Ненормативная лексика — только признак: решение об оставлении
        # обращения без ответа (ст. 11 59-ФЗ) принимает сотрудник.
        response = self.client.post(
            reverse("appeal_create"),
            data=_valid_appeal_payload(
                text="Да пошли вы все, бля, надоели уже!"
            ),
        )

        self.assertRedirects(response, reverse("appeal_success"))

        appeal = Appeal.objects.get()
        self.assertTrue(appeal.has_profanity)
        self.assertTrue(appeal.needs_decision)
        self.assertEqual(appeal.status.name, "Новое")

    def test_repeated_appeal_flagged_not_rejected(self):
        for index in range(2):
            _answered_appeal(
                "repeat@example.com",
                "Вопрос по стипендии",
                f"Текст предыдущего обращения №{index}.",
            )

        response = self.client.post(
            reverse("appeal_create"),
            data=_valid_appeal_payload(
                email="repeat@example.com",
                text="Ещё раз спрашиваю про ту же стипендию.",
            ),
        )

        self.assertRedirects(response, reverse("appeal_success"))

        appeal = Appeal.objects.latest("id")
        self.assertTrue(appeal.is_repeated)
        self.assertEqual(appeal.status.name, "Новое")

        history = appeal.history.first()
        self.assertIn("Требуется решение сотрудника", history.comment)

    def test_create_appeal_without_middle_name(self):
        response = self.client.post(
            reverse("appeal_create"),
            data=_valid_appeal_payload(middle_name=""),
        )

        self.assertRedirects(response, reverse("appeal_success"))
        self.assertEqual(Appeal.objects.first().middle_name, "")

    def test_registration_email_failure_recorded_in_history(self):
        with patch("appeals.views.send_email_safe", return_value=False):
            self.client.post(
                reverse("appeal_create"),
                data=_valid_appeal_payload(),
            )

        appeal = Appeal.objects.get()
        comments = list(appeal.history.values_list("comment", flat=True))
        self.assertTrue(
            any("не доставлено" in comment for comment in comments)
        )


class AppealModelTests(AppealTestCase):
    """
    Проверка вычисляемых методов модели Appeal.
    """

    def _make_appeal(self, **overrides) -> Appeal:
        defaults = dict(
            last_name="Петров",
            first_name="Пётр",
            middle_name="Петрович",
            email="petrov@example.com",
            subject="Тема",
            text="Текст обращения для проверки модели.",
        )
        defaults.update(overrides)
        return Appeal.objects.create(**defaults)

    def test_days_left_future_due_date(self):
        appeal = self._make_appeal()
        appeal.due_date = timezone.now() + timedelta(days=10)
        appeal.save(update_fields=["due_date"])

        self.assertGreaterEqual(appeal.days_left(), 9)
        self.assertFalse(appeal.is_overdue())

    def test_days_left_overdue(self):
        appeal = self._make_appeal()
        appeal.due_date = timezone.now() - timedelta(days=1)
        appeal.save(update_fields=["due_date"])

        self.assertLess(appeal.days_left(), 0)
        self.assertTrue(appeal.is_overdue())

    def test_number_and_hash_generated_on_save(self):
        appeal = self._make_appeal()

        self.assertTrue(appeal.number)
        self.assertEqual(len(appeal.text_hash), 64)

    @override_settings(APPEAL_DUE_DAYS=15)
    def test_due_days_configurable(self):
        appeal = self._make_appeal()

        self.assertEqual(
            round((appeal.due_date - appeal.created_at).total_seconds() / 86400),
            15,
        )

    def test_number_collision_is_retried(self):
        # Имитация гонки: генератор сначала выдаёт уже занятый номер.
        existing = self._make_appeal()

        with patch(
            "appeals.utils.generate_appeal_number",
            side_effect=[existing.number, "2099-01-01-00001"],
        ):
            appeal = self._make_appeal(email="other@example.com")

        self.assertEqual(appeal.number, "2099-01-01-00001")
        self.assertEqual(Appeal.objects.count(), 2)


class AppealStatusChangeTests(AppealTestCase):
    """
    Ручная смена статуса обращения ответственным сотрудником.
    """

    def setUp(self):
        self.status_new = _status("Новое", 1)
        self.status_done = _status("Выполнено", 4)
        self.status_rejected = _status("Отклонено", 5)

        self.appeal = Appeal.objects.create(
            last_name="Сидоров",
            first_name="Сидор",
            middle_name="Сидорович",
            email="sidorov@example.com",
            subject="Тема",
            text="Текст обращения.",
            status=self.status_new,
        )

        self.staff_user = _staff("staff")
        self.client.login(username="staff", password="Password123!")

    def _change(self, status: Status, comment: str):
        return self.client.post(
            reverse("appeal_change_status", args=[self.appeal.pk]),
            data={"status": status.pk, "comment": comment},
        )

    def test_mark_done_with_comment_sets_answer_date(self):
        response = self._change(self.status_done, "Вопрос решён.")

        self.appeal.refresh_from_db()

        self.assertRedirects(
            response,
            reverse("appeal_detail", args=[self.appeal.pk]),
        )
        self.assertEqual(self.appeal.status, self.status_done)
        self.assertIsNotNone(self.appeal.answer_date)
        self.assertEqual(self.appeal.history.count(), 1)

    def test_final_status_requires_comment(self):
        for status in (self.status_done, self.status_rejected):
            self._change(status, "")

            self.appeal.refresh_from_db()
            self.assertEqual(self.appeal.status, self.status_new)

        self.assertEqual(self.appeal.history.count(), 0)

    def test_reject_with_reason(self):
        self._change(
            self.status_rejected,
            "Обращение оставлено без ответа по существу: ч. 3 ст. 11 59-ФЗ.",
        )

        self.appeal.refresh_from_db()
        self.assertEqual(self.appeal.status, self.status_rejected)
        self.assertIsNotNone(self.appeal.answer_date)

    def test_undelivered_decision_does_not_set_answer_date(self):
        with patch("appeals.views.send_email_safe", return_value=False):
            self._change(self.status_done, "Вопрос решён.")

        self.appeal.refresh_from_db()

        self.assertEqual(self.appeal.status, self.status_done)
        self.assertIsNone(self.appeal.answer_date)
        self.assertIn(
            "не доставлено",
            self.appeal.history.first().comment,
        )


class AppealWorkflowTests(AppealTestCase):
    """
    Жизненный цикл обращения:

    - просмотр карточки статус НЕ меняет;
    - «Взять в работу» назначает ответственного и переводит
      «Новое» → «В работе»;
    - доставленный ответ переводит обращение в «Выполнено»,
      недоставленный — оставляет статус прежним;
    - «На уточнении» автоматически не выставляется.
    """

    def setUp(self):
        self.staff_user = _staff("autostaff")
        self.client.login(username="autostaff", password="Password123!")

        self.appeal = Appeal.objects.create(
            last_name="Кузнецов",
            first_name="Олег",
            email="kuznetsov@example.com",
            subject="Тема",
            text="Текст обращения.",
            status=_status("Новое", 1),
        )

    def test_opening_detail_does_not_change_status(self):
        self.client.get(reverse("appeal_detail", args=[self.appeal.pk]))

        self.appeal.refresh_from_db()
        self.assertEqual(self.appeal.status.name, "Новое")
        self.assertIsNone(self.appeal.assignee)
        self.assertEqual(self.appeal.history.count(), 0)

    def test_take_assigns_and_moves_to_in_progress(self):
        self.client.post(reverse("appeal_take", args=[self.appeal.pk]))

        self.appeal.refresh_from_db()
        self.assertEqual(self.appeal.status.name, "В работе")
        self.assertEqual(self.appeal.assignee, self.staff_user)
        self.assertEqual(self.appeal.history.count(), 1)

    def test_take_requires_post(self):
        response = self.client.get(
            reverse("appeal_take", args=[self.appeal.pk])
        )

        self.assertEqual(response.status_code, 405)

    def test_reply_moves_status_to_done(self):
        self.client.post(
            reverse("appeal_reply", args=[self.appeal.pk]),
            data={"text": "Ваш вопрос решён."},
        )

        self.appeal.refresh_from_db()
        self.assertEqual(self.appeal.status.name, "Выполнено")
        self.assertIsNotNone(self.appeal.answer_date)
        self.assertEqual(self.appeal.assignee, self.staff_user)

    def test_failed_reply_keeps_appeal_open(self):
        with patch("appeals.views.send_email_safe", return_value=False):
            self.client.post(
                reverse("appeal_reply", args=[self.appeal.pk]),
                data={"text": "Ваш вопрос решён."},
            )

        self.appeal.refresh_from_db()
        self.assertEqual(self.appeal.status.name, "Новое")
        self.assertIsNone(self.appeal.answer_date)
        self.assertIn(
            "НЕ доставлен",
            self.appeal.history.first().comment,
        )

    def test_forward_assigns_and_moves_to_in_progress(self):
        colleague = _staff("colleague")

        self.client.post(
            reverse("appeal_forward", args=[self.appeal.pk]),
            data={"assignee": colleague.pk, "comment": "Прошу ответить."},
        )

        self.appeal.refresh_from_db()
        self.assertEqual(self.appeal.assignee, colleague)
        self.assertEqual(self.appeal.status.name, "В работе")

    def test_clarification_status_never_set_automatically(self):
        self.client.get(reverse("appeal_detail", args=[self.appeal.pk]))
        self.client.post(reverse("appeal_take", args=[self.appeal.pk]))
        self.client.post(
            reverse("appeal_reply", args=[self.appeal.pk]),
            data={"text": "Ответ заявителю."},
        )

        statuses_seen = set(
            self.appeal.history.values_list("status_to__name", flat=True)
        )
        self.assertNotIn("На уточнении", statuses_seen)


class AccessControlTests(AppealTestCase):
    """
    Проверка прав доступа к списку обращений.
    """

    def setUp(self):
        User.objects.create_user(username="regular", password="Password123!")
        _staff("staff2")

    def test_anonymous_redirected_to_login(self):
        response = self.client.get(reverse("appeal_list"))

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_regular_user_forbidden(self):
        self.client.login(username="regular", password="Password123!")

        response = self.client.get(reverse("appeal_list"))

        self.assertEqual(response.status_code, 403)

    def test_staff_user_allowed(self):
        self.client.login(username="staff2", password="Password123!")

        response = self.client.get(reverse("appeal_list"))

        self.assertEqual(response.status_code, 200)


class AttachmentTests(AppealTestCase):
    """
    Вложения сохраняются под случайными именами и выдаются только
    ответственным сотрудникам (не по MEDIA_URL).
    """

    def setUp(self):
        self.media_root = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media_root)
        self.override.enable()

        _staff("filestaff")
        User.objects.create_user(username="nofiles", password="Password123!")

        self.client.post(
            reverse("appeal_create"),
            data=_valid_appeal_payload(
                files=SimpleUploadedFile(
                    "справка.txt",
                    "содержимое справки".encode("utf-8"),
                    content_type="text/plain",
                ),
            ),
        )
        self.attachment = Attachment.objects.get()

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media_root, ignore_errors=True)

    def test_file_stored_under_random_name(self):
        self.assertEqual(self.attachment.original_filename, "справка.txt")
        self.assertNotIn("справка", self.attachment.file.name)
        self.assertEqual(self.attachment.original_name, "справка.txt")

    def test_staff_can_download(self):
        self.client.login(username="filestaff", password="Password123!")

        response = self.client.get(
            reverse("attachment_download", args=[self.attachment.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(
            b"".join(response.streaming_content).decode("utf-8"),
            "содержимое справки",
        )

    def test_anonymous_and_regular_user_cannot_download(self):
        url = reverse("attachment_download", args=[self.attachment.pk])

        self.assertEqual(self.client.get(url).status_code, 302)

        self.client.login(username="nofiles", password="Password123!")
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_media_url_not_served(self):
        self.client.login(username="filestaff", password="Password123!")

        response = self.client.get("/media/" + self.attachment.file.name)

        self.assertEqual(response.status_code, 404)


class RateLimitTests(TestCase):
    """
    Ограничение частоты отправки обращений с одного IP-адреса.
    """

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    @override_settings(APPEAL_RATE_LIMIT=2, APPEAL_RATE_WINDOW_SECONDS=600)
    def test_third_appeal_in_window_rejected(self):
        for index in range(3):
            response = self.client.post(
                reverse("appeal_create"),
                data=_valid_appeal_payload(
                    email=f"user{index}@example.com",
                    text=f"Текст обращения номер {index}.",
                ),
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Appeal.objects.count(), 2)
        self.assertTrue(response.context["form"].non_field_errors())


class SetLanguageRedirectTests(AppealTestCase):
    """
    Переключение языка не должно перенаправлять на сторонний сайт
    по подставленному заголовку Referer (open redirect).
    """

    def setUp(self):
        _staff("langstaff")
        self.client.login(username="langstaff", password="Password123!")

    def test_external_referer_ignored(self):
        response = self.client.get(
            reverse("set_language", args=["en"]),
            HTTP_REFERER="https://evil.example.com/phish",
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/")

    def test_internal_referer_kept(self):
        response = self.client.get(
            reverse("set_language", args=["en"]),
            HTTP_REFERER="http://testserver/appeals/",
        )

        self.assertEqual(response.url, "http://testserver/appeals/")


class NeedsDecisionFilterTests(AppealTestCase):
    """
    Фильтр «Требуют решения» показывает обращения с признаками
    повторности или ненормативной лексики.
    """

    def setUp(self):
        _staff("flagstaff")
        self.client.login(username="flagstaff", password="Password123!")

        self.flagged = Appeal.objects.create(
            last_name="А",
            first_name="Б",
            email="flag@example.com",
            subject="Тема",
            text="Текст.",
            has_profanity=True,
        )
        self.plain = Appeal.objects.create(
            last_name="В",
            first_name="Г",
            email="plain@example.com",
            subject="Тема",
            text="Другой текст.",
        )

    def test_filter(self):
        response = self.client.get(
            reverse("appeal_list"),
            {"only_needs_decision": "on"},
        )

        appeals = list(response.context["appeals"])
        self.assertIn(self.flagged, appeals)
        self.assertNotIn(self.plain, appeals)


class UserProfileSignalTests(AppealTestCase):
    """
    Проверка автоматического создания профиля пользователя.
    """

    def test_profile_created_on_user_creation(self):
        user = User.objects.create_user(
            username="newuser",
            password="Password123!",
        )

        self.assertTrue(UserProfile.objects.filter(user=user).exists())


class AppealNumberDailyResetTests(AppealTestCase):
    """
    Номер обращения (YYYY-MM-DD-XXXXX) содержит текущую дату, а счётчик
    XXXXX начинается заново с 00001 каждый календарный день.
    """

    @patch("appeals.utils.timezone.localdate")
    def test_counter_resets_on_new_day(self, mock_localdate):
        mock_localdate.return_value = date(2026, 9, 16)

        for index in (1, 2):
            self.client.post(
                reverse("appeal_create"),
                data=_valid_appeal_payload(
                    subject=f"Тема дня один — обращение {index}",
                    text=f"Текст обращения {index} за первый день.",
                    email=f"day1-{index}@example.com",
                ),
            )

        self.assertEqual(
            list(
                Appeal.objects.order_by("id").values_list("number", flat=True)
            ),
            ["2026-09-16-00001", "2026-09-16-00002"],
        )

        mock_localdate.return_value = date(2026, 9, 17)

        self.client.post(
            reverse("appeal_create"),
            data=_valid_appeal_payload(
                subject="Тема дня два",
                text="Текст обращения за второй день.",
                email="day2@example.com",
            ),
        )

        self.assertEqual(
            Appeal.objects.order_by("-id").first().number,
            "2026-09-17-00001",
        )


class AppealRepeatedCheckTests(AppealTestCase):
    """
    Признак повторности (ч. 5 ст. 11 59-ФЗ) выставляется, только если
    тому же заявителю уже НЕОДНОКРАТНО давались ответы по тому же вопросу.
    """

    def _candidate(self, email: str, subject: str, text: str) -> Appeal:
        return Appeal(
            last_name="Кузнецов",
            first_name="Олег",
            email=email,
            subject=subject,
            text=text,
        )

    def test_two_answered_on_same_subject_marks_repeated(self):
        _answered_appeal(
            "k@example.com",
            "Вопрос по общежитию",
            "Когда будет готово место в общежитии?",
        )
        _answered_appeal(
            "k@example.com",
            "Вопрос по общежитию",
            "Уточняю ещё раз вопрос по общежитию.",
        )

        self.assertTrue(
            self._candidate(
                "K@example.com",
                "вопрос по общежитию",
                "Прошу наконец ответить про общежитие.",
            ).is_repeated_check()
        )

    def test_unanswered_previous_appeals_not_counted(self):
        # Обращения без ответа по существу не делают новое повторным:
        # заявитель, которому не ответили, вправе написать снова.
        for index in range(3):
            Appeal.objects.create(
                last_name="Кузнецов",
                first_name="Олег",
                email="wait@example.com",
                subject="Вопрос по общежитию",
                text=f"Текст {index}.",
            )

        self.assertFalse(
            self._candidate(
                "wait@example.com",
                "Вопрос по общежитию",
                "Почему мне не отвечают?",
            ).is_repeated_check()
        )

    def test_different_topics_not_repeated(self):
        _answered_appeal(
            "s@example.com",
            "Вопрос по стипендии",
            "Когда придёт стипендия за сентябрь?",
        )
        _answered_appeal(
            "s@example.com",
            "Вопрос по расписанию",
            "Подскажите расписание пересдач в январе.",
        )

        self.assertFalse(
            self._candidate(
                "s@example.com",
                "Замена справки",
                "Прошу выдать справку об обучении для визы.",
            ).is_repeated_check()
        )

    @override_settings(REPEATED_MIN_ANSWERED=1)
    def test_threshold_configurable(self):
        _answered_appeal(
            "one@example.com",
            "Вопрос по общежитию",
            "Когда будет готово место?",
        )

        self.assertTrue(
            self._candidate(
                "one@example.com",
                "Вопрос по общежитию",
                "Повторяю вопрос.",
            ).is_repeated_check()
        )


class DaysLeftColorTests(AppealTestCase):
    """
    get_days_left_color() должен возвращать "голое" имя варианта
    Bootstrap (danger/warning/success), без префикса "bg-".

    Шаблоны собирают класс как text-bg-{{ days_left_color }};
    с префиксом "bg-" получался бы несуществующий класс
    text-bg-bg-danger, из-за чего бейдж оставался без фона и
    текст был нечитаем (белым по светлому).
    """

    def test_returns_bare_bootstrap_variant_names(self):
        self.assertEqual(get_days_left_color(-1), "danger")
        self.assertEqual(get_days_left_color(0), "warning")
        self.assertEqual(get_days_left_color(7), "warning")
        self.assertEqual(get_days_left_color(8), "success")


class AppealSearchTests(AppealTestCase):
    """
    Поиск в списке обращений должен находить кириллический текст
    независимо от регистра. На SQLite обычный __icontains этого
    не гарантирует: LIKE там регистронезависим только для ASCII.
    """

    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="searchstaff",
            password="Password123!",
        )
        self.staff_user.profile.is_responsible = True
        self.staff_user.profile.save()

        self.appeal = Appeal.objects.create(
            last_name="Загидулина",
            first_name="Инга",
            email="zagidulina@example.com",
            subject="Тема для проверки поиска",
            text="Текст обращения для проверки поиска.",
        )

        self.client.login(
            username="searchstaff",
            password="Password123!",
        )

    def test_search_finds_cyrillic_text_case_insensitively(self):
        response = self.client.get(
            reverse("appeal_list"),
            {"search": "загидулина"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            self.appeal,
            response.context["appeals"],
        )

    def test_search_with_no_match_returns_empty(self):
        response = self.client.get(
            reverse("appeal_list"),
            {"search": "несуществующий текст запроса"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["appeals"]),
            [],
        )

    def test_search_by_full_name_finds_appeal(self):
        # Раньше поиск полным ФИО ("Загидулина Инга") ничего не
        # находил: фамилия и имя хранятся в разных полях, и вся
        # строка не была подстрокой ни одного из них по отдельности.
        response = self.client.get(
            reverse("appeal_list"),
            {"search": "загидулина инга"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            self.appeal,
            response.context["appeals"],
        )

    def test_search_by_full_name_wrong_person_not_found(self):
        # Слова из разных обращений не должны "склеиваться".
        Appeal.objects.create(
            last_name="Петров",
            first_name="Инга",
            email="petrov@example.com",
            subject="Другая тема",
            text="Другой текст.",
        )

        response = self.client.get(
            reverse("appeal_list"),
            # "Загидулина" есть только у self.appeal, "Петров" —
            # только у только что созданного — вместе не должны
            # найти ни одно из двух обращений.
            {"search": "загидулина петров"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["appeals"]),
            [],
        )


class AppealListDefaultFilterTests(AppealTestCase):
    """
    По умолчанию список обращений должен скрывать "Выполнено" и
    "Отклонено" — их можно посмотреть либо через кнопку "Показать
    все", либо явно выбрав такой статус в фильтре.
    """

    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="liststaff",
            password="Password123!",
        )
        self.staff_user.profile.is_responsible = True
        self.staff_user.profile.save()

        self.status_new, _ = Status.objects.get_or_create(
            name="Новое",
            defaults={"color": "#0d6efd", "order": 1},
        )
        self.status_done, _ = Status.objects.get_or_create(
            name="Выполнено",
            defaults={"color": "#198754", "order": 4},
        )

        self.appeal_new = Appeal.objects.create(
            last_name="Активный",
            first_name="Заявитель",
            email="active@example.com",
            subject="Актуальная тема",
            text="Актуальный текст обращения.",
            status=self.status_new,
        )
        self.appeal_done = Appeal.objects.create(
            last_name="Закрытый",
            first_name="Заявитель",
            email="done@example.com",
            subject="Закрытая тема",
            text="Закрытый текст обращения.",
            status=self.status_done,
        )

        self.client.login(
            username="liststaff",
            password="Password123!",
        )

    def test_default_hides_done(self):
        response = self.client.get(reverse("appeal_list"))

        appeals = response.context["appeals"]

        self.assertIn(self.appeal_new, appeals)
        self.assertNotIn(self.appeal_done, appeals)

    def test_show_all_reveals_done(self):
        response = self.client.get(
            reverse("appeal_list"),
            {"show_all": "1"},
        )

        appeals = response.context["appeals"]

        self.assertIn(self.appeal_new, appeals)
        self.assertIn(self.appeal_done, appeals)

    def test_explicit_status_filter_overrides_default(self):
        response = self.client.get(
            reverse("appeal_list"),
            {"status": self.status_done.pk},
        )

        appeals = response.context["appeals"]

        self.assertIn(self.appeal_done, appeals)
        self.assertNotIn(self.appeal_new, appeals)


class SendEmailSafeTests(AppealTestCase):
    """
    send_email_safe() отправляет письмо в отдельном потоке (чтобы
    медленный/недоступный SMTP не "вешал" страницу), но для
    быстрого backend'а (в тестах Django подменяет его на locmem)
    результат должен возвращаться, как и раньше, — с корректным
    True/False, без гонок.
    """

    def test_returns_true_and_delivers_for_fast_backend(self):
        from django.core import mail

        from .utils import send_email_safe

        sent = send_email_safe(
            subject="Тема письма",
            message="Текст письма.",
            recipient="someone@example.com",
        )

        self.assertTrue(sent)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["someone@example.com"])

    def test_returns_false_without_recipient(self):
        from .utils import send_email_safe

        sent = send_email_safe(
            subject="Тема",
            message="Текст",
            recipient="",
        )

        self.assertFalse(sent)


class AdminUserProfileInlineTests(AppealTestCase):
    """
    Роль пользователя (UserProfile.is_responsible/is_admin_user)
    должна быть редактируемой прямо на странице
    /admin/auth/user/.../change/, а создание нового пользователя
    через админку не должно падать из-за конфликта между сигналом
    post_save и инлайн-формсетом UserProfile.
    """

    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            username="siteadmin",
            email="admin@example.com",
            password="Password123!",
        )

        self.client.login(
            username="siteadmin",
            password="Password123!",
        )

    def test_add_user_via_admin_does_not_crash(self):
        response = self.client.post(
            reverse("admin:auth_user_add"),
            data={
                "username": "newstaffuser",
                "password1": "Sup3rSecret!42",
                "password2": "Sup3rSecret!42",
            },
        )

        # Успешное создание в админке — это редирект (302) на
        # страницу изменения пользователя. Если бы инлайн-формсет
        # столкнулся с сигналом post_save (IntegrityError), запрос
        # завершился бы ошибкой сервера, а не редиректом.
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            User.objects.filter(username="newstaffuser").exists()
        )

    def test_change_page_shows_profile_role_fields(self):
        target_user = User.objects.create_user(
            username="targetuser",
            password="Password123!",
        )

        response = self.client.get(
            reverse(
                "admin:auth_user_change",
                args=[target_user.pk],
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "is_responsible")


class AppealStatusCheckPageTests(AppealTestCase):
    """
    Публичная страница проверки статуса обращения по номеру
    и email — доступна без входа в систему.
    """

    def setUp(self):
        self.appeal = Appeal.objects.create(
            last_name="Романова",
            first_name="Мария",
            email="romanova@example.com",
            subject="Тема",
            text="Текст обращения для проверки статуса.",
        )

    def test_page_accessible_anonymously(self):
        response = self.client.get(reverse("appeal_status_check"))

        self.assertEqual(response.status_code, 200)

    def test_correct_number_and_email_shows_appeal(self):
        response = self.client.post(
            reverse("appeal_status_check"),
            data={
                "number": self.appeal.number,
                # Регистр email не должен иметь значения.
                "email": "ROMANOVA@example.com",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["appeal"].pk,
            self.appeal.pk,
        )
        self.assertFalse(response.context["not_found"])

    def test_wrong_email_does_not_reveal_appeal(self):
        response = self.client.post(
            reverse("appeal_status_check"),
            data={
                "number": self.appeal.number,
                "email": "not-the-owner@example.com",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["appeal"])
        self.assertTrue(response.context["not_found"])


class ReplyTemplateTests(AppealTestCase):
    """
    Шаблоны ответов должны быть доступны в контексте карточки
    обращения, чтобы их можно было выбрать при ответе заявителю.
    """

    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="templatestaff",
            password="Password123!",
        )
        self.staff_user.profile.is_responsible = True
        self.staff_user.profile.save()

        self.appeal = Appeal.objects.create(
            last_name="Фёдоров",
            first_name="Иван",
            email="fedorov@example.com",
            subject="Тема",
            text="Текст обращения.",
        )

        self.template = ReplyTemplate.objects.create(
            title="Стипендия — стандартный ответ",
            text="Стипендия начисляется до 5 числа месяца.",
        )

        self.client.login(
            username="templatestaff",
            password="Password123!",
        )

    def test_reply_templates_in_detail_context(self):
        response = self.client.get(
            reverse("appeal_detail", args=[self.appeal.pk]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            self.template,
            response.context["reply_templates"],
        )
        self.assertContains(response, self.template.title)


class ReplyTemplateManagementTests(AppealTestCase):
    """
    Шаблоны ответов можно создавать, редактировать и удалять прямо
    на сайте — без входа в Django admin и без роли администратора
    приложения. Доступ — тот же staff_required_view, что и у
    остального рабочего кабинета (is_responsible или is_admin_user),
    поэтому здесь намеренно используется ОБЫЧНЫЙ ответственный
    сотрудник (is_responsible=True, is_admin_user=False), чтобы
    проверить именно это: возможность есть без прав администратора.
    """

    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="tplstaff",
            password="Password123!",
        )
        self.staff_user.profile.is_responsible = True
        self.staff_user.profile.is_admin_user = False
        self.staff_user.profile.save()

        self.regular_user = User.objects.create_user(
            username="tplregular",
            password="Password123!",
        )

        self.template = ReplyTemplate.objects.create(
            title="Старое название",
            text="Старый текст шаблона.",
        )

    def test_list_requires_staff_access(self):
        # Обычный пользователь без роли не должен попасть на страницу.
        self.client.login(
            username="tplregular",
            password="Password123!",
        )

        response = self.client.get(reverse("reply_template_list"))

        self.assertEqual(response.status_code, 403)

    def test_ordinary_staff_can_create_template(self):
        # Ключевая проверка: создаёт обычный ответственный сотрудник,
        # а не администратор приложения.
        self.client.login(
            username="tplstaff",
            password="Password123!",
        )

        response = self.client.post(
            reverse("reply_template_create"),
            data={
                "title": "Пересдача — стандартный ответ",
                "text": "Пересдача возможна по заявлению в деканат.",
            },
        )

        self.assertRedirects(
            response,
            reverse("reply_template_list"),
        )
        self.assertTrue(
            ReplyTemplate.objects.filter(
                title="Пересдача — стандартный ответ",
            ).exists()
        )

    def test_ordinary_staff_can_edit_template(self):
        self.client.login(
            username="tplstaff",
            password="Password123!",
        )

        response = self.client.post(
            reverse("reply_template_edit", args=[self.template.pk]),
            data={
                "title": "Новое название",
                "text": "Новый текст шаблона.",
            },
        )

        self.assertRedirects(
            response,
            reverse("reply_template_list"),
        )

        self.template.refresh_from_db()
        self.assertEqual(self.template.title, "Новое название")
        self.assertEqual(self.template.text, "Новый текст шаблона.")

    def test_ordinary_staff_can_delete_template(self):
        self.client.login(
            username="tplstaff",
            password="Password123!",
        )

        response = self.client.post(
            reverse("reply_template_delete", args=[self.template.pk]),
        )

        self.assertRedirects(
            response,
            reverse("reply_template_list"),
        )
        self.assertFalse(
            ReplyTemplate.objects.filter(pk=self.template.pk).exists()
        )

    def test_delete_requires_post(self):
        # @require_POST — GET-запрос на удаление должен отклоняться,
        # чтобы обычная ссылка/предзагрузка страницы не удаляла шаблон.
        self.client.login(
            username="tplstaff",
            password="Password123!",
        )

        response = self.client.get(
            reverse("reply_template_delete", args=[self.template.pk]),
        )

        self.assertEqual(response.status_code, 405)
        self.assertTrue(
            ReplyTemplate.objects.filter(pk=self.template.pk).exists()
        )


class ReplySignatureTests(AppealTestCase):
    """
    "Развёрнутое" окно ответа позволяет изменить подпись письма
    (ReplyForm.signature) — если её не меняли (или окно осталось
    свёрнутым), используется settings.DEFAULT_REPLY_SIGNATURE.
    """

    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="sigstaff",
            password="Password123!",
        )
        self.staff_user.profile.is_responsible = True
        self.staff_user.profile.save()
        self.client.login(username="sigstaff", password="Password123!")

        self.appeal = Appeal.objects.create(
            last_name="Григорьев",
            first_name="Максим",
            email="grigoriev@example.com",
            subject="Тема",
            text="Текст обращения.",
        )

    def test_reply_uses_default_signature_when_not_provided(self):
        from django.conf import settings
        from django.core import mail

        self.client.post(
            reverse("appeal_reply", args=[self.appeal.pk]),
            data={"text": "Ответ заявителю."},
        )

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(
            settings.DEFAULT_REPLY_SIGNATURE,
            mail.outbox[0].body,
        )

    def test_reply_uses_custom_signature_when_provided(self):
        from django.core import mail

        self.client.post(
            reverse("appeal_reply", args=[self.appeal.pk]),
            data={
                "text": "Ответ заявителю.",
                "signature": "С уважением,\nДеканат (лично Иванов И.И.)",
            },
        )

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(
            "Деканат (лично Иванов И.И.)",
            mail.outbox[0].body,
        )
