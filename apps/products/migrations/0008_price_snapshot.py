from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('products', '0007_pricehistory')]
    operations = [
        migrations.AddField(model_name='pricehistory', name='title', field=models.CharField(max_length=500, blank=True)),
        migrations.AddField(model_name='pricehistory', name='market', field=models.CharField(max_length=2, blank=True, default='')),
        migrations.AddField(model_name='pricehistory', name='currency', field=models.CharField(max_length=5, blank=True, default='')),
        migrations.AddField(model_name='pricehistory', name='batch_id', field=models.UUIDField(null=True, blank=True, db_index=True)),
        migrations.AlterField(model_name='pricehistory', name='url', field=models.URLField(max_length=2000, blank=True)),
        migrations.AlterField(model_name='pricehistory', name='in_stock', field=models.BooleanField(null=True, blank=True, default=None)),
        migrations.AddIndex(model_name='pricehistory', index=models.Index(fields=['product', 'market', '-fetched_at'], name='price_product_market_idx')),
    ]
