from django.db import migrations


DEFAULT_STATUSES = [
    {"name": "Новое", "color": "#0d6efd", "order": 1},
    {"name": "В работе", "color": "#6f42c1", "order": 2},
    {"name": "На уточнении", "color": "#fd7e14", "order": 3},
    {"name": "Выполнено", "color": "#198754", "order": 4},
    {"name": "Отклонено", "color": "#dc3545", "order": 5},
]


def seed_statuses(apps, schema_editor):
    """
    Создаёт стандартный набор статусов обращений, если их ещё нет.
    """

    Status = apps.get_model("appeals", "Status")

    for item in DEFAULT_STATUSES:
        Status.objects.get_or_create(
            name=item["name"],
            defaults={
                "color": item["color"],
                "order": item["order"],
            },
        )


def remove_statuses(apps, schema_editor):
    """
    Откат: удаляет стандартные статусы (если на них нет ссылок).
    """

    Status = apps.get_model("appeals", "Status")

    Status.objects.filter(
        name__in=[item["name"] for item in DEFAULT_STATUSES]
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("appeals", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_statuses, remove_statuses),
    ]
