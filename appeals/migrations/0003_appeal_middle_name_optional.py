from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("appeals", "0002_seed_statuses"),
    ]

    operations = [
        migrations.AlterField(
            model_name="appeal",
            name="middle_name",
            field=models.CharField(
                blank=True,
                max_length=150,
                verbose_name="Отчество",
            ),
        ),
    ]
