from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('monitor', '0011_access_request'),
    ]

    operations = [
        migrations.CreateModel(
            name='AlarmSound',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('audio', models.BinaryField()),
                ('content_type', models.CharField(default='audio/mpeg', max_length=40)),
            ],
        ),
        migrations.AddField(
            model_name='systemsettings',
            name='alarm_audio_name',
            field=models.CharField(blank=True, editable=False, help_text='File name of the custom alarm sound, if one is uploaded', max_length=120),
        ),
    ]
