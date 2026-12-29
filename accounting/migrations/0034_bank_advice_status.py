import accounting.scope
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies=[('accounting','0033_register_bank_ledgers')]
    operations=[migrations.CreateModel(name='BankAdviceStatus',fields=[
        ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
        ('printed',models.BooleanField(default=False)),
        ('emailed',models.BooleanField(default=False)),
        ('email',models.EmailField(blank=True,max_length=254)),
        ('company',models.ForeignKey(default=accounting.scope.company_id,on_delete=models.PROTECT,to='accounting.book')),
        ('journal',models.OneToOneField(on_delete=models.PROTECT,to='accounting.journalline')),
    ])]
