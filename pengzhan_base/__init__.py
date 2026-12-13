from . import models


def post_init_hook(env):
    # 首次安装时为已有联系人补齐身份，重复执行不会改动已编码联系人。
    env['res.partner']._backfill_partner_identity()
