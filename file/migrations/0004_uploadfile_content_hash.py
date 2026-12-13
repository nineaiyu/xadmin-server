"""UploadFile 新增内容指纹列（整文件 SHA-256，秒传命中依据）。

可空默认空串：单请求直传不计算指纹（保持既有行为与零回填成本），
只有分片上传合并期会写入；历史行留空即不参与秒传，reverse 无副作用。
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("file", "0003_alter_uploadsession_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="uploadfile",
            name="content_hash",
            field=models.CharField(blank=True, db_index=True, default="", max_length=64, verbose_name="Content hash"),
        ),
    ]
