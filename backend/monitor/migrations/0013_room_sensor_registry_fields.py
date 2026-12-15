from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [('monitor', '0012_alarm_sound')]

    operations = [
        migrations.AddField(model_name='classroom', name='floor', field=models.CharField(max_length=30, blank=True)),
        migrations.AddField(model_name='classroom', name='location', field=models.CharField(max_length=120, blank=True)),
        migrations.AddField(model_name='classroom', name='installed_on', field=models.DateField(null=True, blank=True)),
        migrations.AddField(model_name='classroom', name='technician', field=models.CharField(max_length=120, blank=True, help_text='Laboratory technician')),
        migrations.AddField(model_name='sensor', name='calibrated_on', field=models.DateField(null=True, blank=True, help_text='Date of last calibration')),
    ]
