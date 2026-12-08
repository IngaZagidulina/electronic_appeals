from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("appeals", "0003_appeal_middle_name_optional"),
    ]

    operations = [
        migrations.CreateModel(
            name="ReplyTemplate",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "title",
                    models.CharField(
                        max_length=150,
                        verbose_name="Название",
                    ),
                ),
                (
                    "text",
                    models.TextField(
                        verbose_name="Текст шаблона",
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(
                        auto_now_add=True,
                        verbose_name="Создан",
                    ),
                ),
            ],
            options={
                "verbose_name": "Шаблон ответа",
                "verbose_name_plural": "Шаблоны ответов",
                "ordering": ["title"],
            },
        ),
    ]
