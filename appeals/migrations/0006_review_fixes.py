"""
Изменения по результатам проверки:

- Appeal.has_profanity — признак ненормативной лексики (обращение больше
  не отклоняется автоматически, решение принимает сотрудник);
- Appeal.consent_at — момент получения согласия на обработку ПДн;
- Appeal.is_repeated — уточнён смысл признака (help_text);
- Attachment.original_filename — исходное имя файла;
- Attachment.file — файлы сохраняются под случайными именами.
"""

from django.db import migrations, models

import appeals.models


class Migration(migrations.Migration):

    dependencies = [
        ("appeals", "0005_alter_replytemplate_title"),
    ]

    operations = [
        migrations.AddField(
            model_name="appeal",
            name="has_profanity",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Признак выставляется автоматически и требует решения "
                    "сотрудника: обращение НЕ отклоняется автоматически."
                ),
                verbose_name="Обнаружена ненормативная лексика",
            ),
        ),
        migrations.AddField(
            model_name="appeal",
            name="consent_at",
            field=models.DateTimeField(
                blank=True,
                null=True,
                verbose_name="Согласие на обработку ПДн получено",
            ),
        ),
        migrations.AlterField(
            model_name="appeal",
            name="is_repeated",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Признак выставляется автоматически и требует решения "
                    "сотрудника: обращение НЕ отклоняется автоматически."
                ),
                verbose_name="Повторное обращение",
            ),
        ),
        migrations.AddField(
            model_name="attachment",
            name="original_filename",
            field=models.CharField(
                blank=True,
                max_length=255,
                verbose_name="Исходное имя файла",
            ),
        ),
        migrations.AlterField(
            model_name="attachment",
            name="file",
            field=models.FileField(
                upload_to=appeals.models.attachment_upload_to,
                verbose_name="Файл",
            ),
        ),
    ]
