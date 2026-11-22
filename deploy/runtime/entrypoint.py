"""从只读凭据生成私有运行配置，避免密码出现在命令参数或镜像内。"""
import configparser
import os
from pathlib import Path
import sys


def main():
    """合并环境配置与凭据，以 Odoo 用户启动；不自动建库或升级。"""
    config = configparser.ConfigParser(interpolation=None)
    with open('/etc/odoo/odoo.conf', encoding='utf-8') as source:
        config.read_file(source)
    for option, filename in (
        ('db_password', 'db_password'), ('admin_passwd', 'admin_password'),
    ):
        value = Path('/run/secrets', filename).read_text(encoding='utf-8').strip()
        if not value or '\n' in value or '\r' in value:
            raise ValueError('Invalid secret file: ' + filename)
        config['options'][option] = value
    target = '/tmp/pengzhan-odoo.conf'
    os.umask(0o077)
    with open(target, 'w', encoding='utf-8') as stream:
        config.write(stream)
    args = sys.argv[1:] or ['odoo']
    if args[0] != 'odoo':
        raise ValueError('Only the Odoo entrypoint is supported')
    # 配置路径由入口统一指定，防止升级命令误用默认配置及其他数据库。
    if any(arg in ('-c', '--config') or arg.startswith('--config=') for arg in args[1:]):
        raise ValueError('Configuration is supplied by the entrypoint')
    os.execvp('odoo', ['odoo', *args[1:], '--config', target])


if __name__ == '__main__':
    main()
