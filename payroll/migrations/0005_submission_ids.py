from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('payroll', '0004_homeworkratechange'),
    ]

    operations = [
        migrations.AddField(
            model_name='homeworkpayment',
            name='request_id',
            field=models.UUIDField(editable=False, null=True, unique=True),
        ),
        migrations.AddField(
            model_name='homeworkwork',
            name='request_id',
            field=models.UUIDField(editable=False, null=True, unique=True),
        ),
        migrations.AddField(
            model_name='payout',
            name='request_id',
            field=models.UUIDField(editable=False, null=True, unique=True),
        ),
    ]
