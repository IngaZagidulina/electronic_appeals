# -*- coding: utf-8 -*-
"""
Команда загрузки демонстрационных данных.

    python manage.py seed_demo          – загрузить демо-данные
    python manage.py seed_demo --flush  – удалить ранее загруженные
                                          демо-данные и загрузить заново

Создаются:
  * учётные записи сотрудника (employee) и администратора приложения
    (admin_app) с демонстрационными паролями;
  * шаблоны ответов на типовые вопросы;
  * обращения в различных статусах с историей обработки, включая
    примеры повторного обращения и обращения с признаком
    ненормативной лексики.

Демонстрационные обращения помечаются адресами в домене example.com
(зарезервирован для документации и примеров), что позволяет безопасно
удалить их ключом --flush. Данные предназначены только для
ознакомления и в рабочей эксплуатации не используются.
"""

from __future__ import annotations

from datetime import timedelta

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.utils import timezone

from appeals.models import (
    Appeal,
    AppealHistory,
    ReplyTemplate,
    Status,
)

DEMO_EMAIL_DOMAIN = "@example.com"

DEMO_USERS = {
    "employee": {
        "password": "Employee#2026",
        "first_name": "Мария",
        "last_name": "Иванова",
        "is_responsible": True,
        "is_admin_user": False,
    },
    "admin_app": {
        "password": "Admin#2026",
        "first_name": "Ольга",
        "last_name": "Смирнова",
        "is_responsible": False,
        "is_admin_user": True,
    },
}

DEMO_TEMPLATES = [
    (
        "Справка об обучении – стандартный ответ",
        "Здравствуйте! Справка об обучении будет готова в течение "
        "трёх рабочих дней. Получить её можно в деканате (кабинет "
        "деканата) в часы приёма. При себе иметь документ, "
        "удостоверяющий личность.",
    ),
    (
        "Стипендия – стандартный ответ",
        "Здравствуйте! Назначение стипендии производится по итогам "
        "экзаменационной сессии в соответствии с Положением о "
        "стипендиальном обеспечении. Информация о размере и сроках "
        "выплаты публикуется на сайте факультета.",
    ),
    (
        "Пересдача – стандартный ответ",
        "Здравствуйте! Пересдачи проводятся в соответствии с "
        "расписанием, утверждённым деканатом. Для допуска к "
        "пересдаче необходимо ликвидировать академическую "
        "задолженность в установленный срок.",
    ),
    (
        "Повторное обращение – прекращение переписки",
        "Здравствуйте! По Вашему вопросу ранее неоднократно давались "
        "ответы по существу. В соответствии с частью 5 статьи 11 "
        "Федерального закона № 59-ФЗ переписка по данному вопросу "
        "прекращается.",
    ),
]

# (дней назад, фамилия, имя, тема, текст, статус, флаги)
DEMO_APPEALS = [
    (38, "Петров", "Иван", "Справка об обучении",
     "Прошу выдать справку об обучении для предъявления по месту "
     "работы родителя. Обучаюсь на 2 курсе направления «Прикладная "
     "информатика».", "Выполнено", {}),
    (35, "Сидорова", "Анна", "Вопрос о расписании пересдач",
     "Здравствуйте! Подскажите, когда будет опубликовано расписание "
     "пересдач осеннего семестра? В личном кабинете информации нет.",
     "Выполнено", {}),
    (30, "Козлов", "Дмитрий", "Перевод на бюджетную форму обучения",
     "Прошу рассмотреть возможность перевода на бюджетную форму "
     "обучения. Успеваемость: средний балл 4,8, задолженностей нет.",
     "Выполнено", {}),
    (27, "Петров", "Иван", "Справка об обучении",
     "Прошу выдать справку об обучении для предъявления по месту "
     "работы родителя. Обучаюсь на 2 курсе направления «Прикладная "
     "информатика».", "Выполнено", {}),
    (24, "Морозова", "Елена", "Ошибка в ведомости",
     "Добрый день! В электронной ведомости по дисциплине «Базы "
     "данных» указана оценка, не соответствующая результату "
     "экзамена. Прошу проверить и исправить.", "Выполнено", {}),
    (20, "Никитин", "Артём", "Отчисление по собственному желанию",
     "Прошу разъяснить порядок отчисления по собственному желанию "
     "и перечень необходимых документов.", "Отклонено", {}),
    (16, "Петров", "Иван", "Справка об обучении",
     "Прошу выдать справку об обучении для предъявления по месту "
     "работы родителя. Обучаюсь на 2 курсе направления «Прикладная "
     "информатика».", "На уточнении", {"is_repeated": True}),
    (12, "Волкова", "Ольга", "Расписание экзаменов",
     "Расписание экзаменов составлено безобразно: три экзамена "
     "подряд без окон. Кто вообще так составляет, это просто бред!",
     "В работе", {"has_profanity": True}),
    (9, "Соколов", "Максим", "Академический отпуск",
     "Здравствуйте! По состоянию здоровья мне рекомендован "
     "академический отпуск. Прошу сообщить порядок оформления и "
     "сроки подачи документов.", "В работе", {}),
    (5, "Лебедева", "Мария", "Стипендия за сентябрь",
     "Добрый день! Стипендия за сентябрь не поступила, хотя сессия "
     "закрыта на «отлично». Прошу разобраться.", "Новое", {}),
    (2, "Фёдоров", "Алексей", "Общежитие на время сессии",
     "Прошу предоставить место в общежитии на период зимней "
     "экзаменационной сессии. Проживаю в другом городе.",
     "Новое", {}),
    (0, "Орлова", "Татьяна", "Благодарность преподавателю",
     "Хочу выразить благодарность преподавателю кафедры за "
     "качественную организацию практических занятий и помощь в "
     "подготовке курсовой работы.", "Новое", {}),
]


class Command(BaseCommand):
    help = (
        "Загружает демонстрационные данные (обращения, шаблоны, "
        "учётные записи). Ключ --flush предварительно удаляет "
        "ранее загруженные демо-данные."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--flush",
            action="store_true",
            help="Удалить ранее загруженные демо-данные перед загрузкой.",
        )

    def handle(self, *args, **options):
        if options["flush"]:
            self._flush()

        statuses = {s.name: s for s in Status.objects.all()}
        missing = {"Новое", "В работе", "На уточнении", "Выполнено",
                   "Отклонено"} - set(statuses)
        if missing:
            self.stderr.write(
                self.style.ERROR(
                    "Не найдены статусы: "
                    + ", ".join(sorted(missing))
                    + ". Сначала выполните python manage.py migrate."
                )
            )
            return

        users = self._create_users()
        self._create_templates()
        created = self._create_appeals(statuses, users["employee"])

        self.stdout.write(self.style.SUCCESS(
            f"Демо-данные загружены: обращений – {created}, "
            f"шаблонов – {len(DEMO_TEMPLATES)}, учётных записей – 2 "
            "(employee, admin_app)."
        ))

    def _flush(self):
        """Удаляет ранее загруженные демо-данные."""
        deleted_appeals, _ = Appeal.objects.filter(
            email__iendswith=DEMO_EMAIL_DOMAIN
        ).delete()
        for username in DEMO_USERS:
            User.objects.filter(username=username).delete()
        ReplyTemplate.objects.filter(
            title__in=[t for t, _ in DEMO_TEMPLATES]
        ).delete()
        self.stdout.write(
            f"Удалено демо-объектов (с историей и вложениями): "
            f"{deleted_appeals}."
        )

    def _create_users(self):
        users = {}
        for username, data in DEMO_USERS.items():
            user, created = User.objects.get_or_create(
                username=username,
                defaults={
                    "first_name": data["first_name"],
                    "last_name": data["last_name"],
                },
            )
            if created:
                user.set_password(data["password"])
                user.save()
            profile = user.profile
            profile.is_responsible = data["is_responsible"]
            profile.is_admin_user = data["is_admin_user"]
            profile.save()
            users[username] = user
        return users

    def _create_templates(self):
        for title, text in DEMO_TEMPLATES:
            ReplyTemplate.objects.get_or_create(
                title=title, defaults={"text": text}
            )

    def _create_appeals(self, statuses, employee):
        now = timezone.now()
        created = 0

        for days_ago, last_name, first_name, subject, text, \
                status_name, flags in DEMO_APPEALS:
            email = (
                f"{last_name.lower()}{DEMO_EMAIL_DOMAIN}"
            )
            created_at = now - timedelta(days=days_ago, hours=3)
            due_date = created_at + timedelta(days=30)
            number = f"{created_at:%Y-%m-%d}-{days_ago + 1:05d}"

            if Appeal.objects.filter(number=number).exists():
                continue

            status = statuses[status_name]
            answered = status_name in ("Выполнено", "Отклонено")

            appeal = Appeal.objects.create(
                number=number,
                last_name=last_name,
                first_name=first_name,
                email=email,
                subject=subject,
                text=text,
                status=status,
                due_date=due_date,
                consent_at=created_at,
                answer_date=(
                    created_at + timedelta(days=5) if answered else None
                ),
                assignee=(
                    employee if status_name != "Новое" else None
                ),
                is_repeated=flags.get("is_repeated", False),
                has_profanity=flags.get("has_profanity", False),
            )
            # auto_now_add не даёт задать дату при создании –
            # обновляем даты напрямую в БД.
            Appeal.objects.filter(pk=appeal.pk).update(
                created_at=created_at,
                updated_at=created_at,
            )

            history = [
                (created_at, None, statuses["Новое"], None,
                 "Обращение зарегистрировано."),
            ]
            if status_name != "Новое":
                history.append((
                    created_at + timedelta(hours=20),
                    statuses["Новое"], statuses["В работе"],
                    employee, "Обращение принято в работу.",
                ))
            if status_name == "На уточнении":
                history.append((
                    created_at + timedelta(days=2),
                    statuses["В работе"], statuses["На уточнении"],
                    employee,
                    "Заявителю направлен запрос уточняющих сведений.",
                ))
            if status_name == "Выполнено":
                history.append((
                    created_at + timedelta(days=5),
                    statuses["В работе"], statuses["Выполнено"],
                    employee,
                    "Подготовлен и направлен ответ по существу; "
                    "доставка письма подтверждена.",
                ))
            if status_name == "Отклонено":
                history.append((
                    created_at + timedelta(days=5),
                    statuses["В работе"], statuses["Отклонено"],
                    employee,
                    "Направлен мотивированный отказ (ст. 11 59-ФЗ); "
                    "доставка письма подтверждена.",
                ))

            for dt, s_from, s_to, user, comment in history:
                entry = AppealHistory.objects.create(
                    appeal=appeal,
                    user=user,
                    status_from=s_from,
                    status_to=s_to,
                    comment=comment,
                )
                AppealHistory.objects.filter(pk=entry.pk).update(
                    created_at=dt
                )

            created += 1

        return created
