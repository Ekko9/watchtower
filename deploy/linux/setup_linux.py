#!/usr/bin/env python3
"""Offline deployment and health checks for Watchtower."""
import argparse
import grp
import datetime
import getpass
import http.cookiejar
import ipaddress
import json
import os
import pwd
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path('/opt/watch')
LIVE = BASE/'python'
CFG = BASE/'watchtower.env'
MYSQL = BASE/'mysql.json'
UNIT = Path('/etc/systemd/system/watchalert.service')
PACKAGE = Path(__file__).resolve().parent
WORK = Path(sys.argv[1])
RUNTIME = WORK/'python'
STAGE = WORK/'stage'
PY = RUNTIME/'bin/python3.12'
STAMP = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def call(*cmd, **opts):
    return subprocess.run(cmd, check=True, **opts)


def ctl(*args, check=True):
    return subprocess.run(['systemctl', *args], check=check, timeout=100)


def request(port, route, data=None, *, opener=HTTP):
    origin = f'http://127.0.0.1:{port}'
    payload = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(origin + route, data=payload, headers={'Content-Type':'application/json'})
    if payload is not None:
        req.add_header('Origin', origin)
    with opener.open(req,timeout=12) as r:
        return json.load(r) if route.startswith('/api/') else r.read()


def check_health(port, dbtype, child=None):
    for _ in range(45):
        require(child is None or child.poll() is None, '临时应用启动失败')
        try:
            result = request(port, '/api/health')
        except OSError:
            time.sleep(.5)
            continue
        require(result.get('status')=='UP' and result.get('database')==dbtype, '健康检查数据库类型不符')
        require(b'WATCHTOWER' in request(port, '/') and len(request(port,'/static/theme.css')) > 500, '页面资源不完整')
        return
    raise RuntimeError('健康检查失败，请查看 journalctl -u watchalert -n 60')


def self_check_session(port, env):
    """Verify first sign-in and password rotation on the disposable SQLite instance."""
    require(env.get('WATCH_SQLITE') == str(WORK/'probe.sqlite3') and not env.get('WATCH_MYSQL_FILE')
            and env.get('WATCH_DB_TYPE', 'sqlite') == 'sqlite',
            '自检只能使用临时 SQLite 数据库')
    try:
        request(port, '/api/overview')
    except urllib.error.HTTPError as exc:
        require(exc.code == 401, '未登录访问大屏时应返回 401')
    else:
        raise RuntimeError('大屏接口允许匿名访问')
    session = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    account = dict(username='admin', password='Watchtower@123')
    login = request(port, '/api/auth/login', account, opener=session)
    require(login['user']['mustChangePassword'], '首次登录未要求修改密码')
    try:
        request(port, '/api/overview', opener=session)
    except urllib.error.HTTPError as exc:
        require(exc.code == 403, '首次改密前访问大屏时应返回 403')
    else:
        raise RuntimeError('首次改密前允许访问大屏')
    new_password = secrets.token_urlsafe(24)
    request(port, '/api/auth/password', dict(currentPassword=account['password'], newPassword=new_password),
            opener=session)
    require(not request(port, '/api/auth/status', opener=session)['authenticated'], '改密后旧会话仍然有效')
    account['password'] = new_password
    login = request(port, '/api/auth/login', account, opener=session)
    require(login['authenticated'] and not login['user']['mustChangePassword'], '改密后登录失败')
    return session


def stage_and_test():
    print('正在离线安装依赖并验证页面、登录、SQLite 和 HttpRunner…', flush=True)
    shutil.copytree(PACKAGE/'app',STAGE)
    shutil.copyfile(PACKAGE/'entry.py',STAGE/'entry.py')
    call(PY, '-I','-m','pip','--isolated','install','--no-index','--no-deps','--no-compile',
         '--only-binary=:all:', '--disable-pip-version-check','--root-user-action=ignore','-q',
         '--find-links',PACKAGE/'wheels','-r',STAGE/'requirements.txt')
    call(PY,'-I','-B','-c','from httprunner import HttpRunner,Config,RunRequest,Step; import fastapi,uvicorn,pymysql,yaml')
    env = {'PATH':os.environ['PATH'], 'PYTHONUTF8':'1', 'WATCH_JOBS':'0',
           'WATCH_SQLITE':str(WORK/'probe.sqlite3'),'WATCH_ALLOWED':'127.0.0.1/32',
           'HOME':str(WORK),'PYTHONDONTWRITEBYTECODE':'1'}
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port = sock.getsockname()[1]
        child = subprocess.Popen([PY,'-m','uvicorn','entry:app','--fd',str(sock.fileno()),
                                 '--no-proxy-headers','--log-level','error','--no-access-log'],
                                 pass_fds=(sock.fileno(),),cwd=STAGE,env=env)
        try:
            check_health(port,'SQLite',child)
            session = self_check_session(port, env)
            require(len(request(port,'/api/channels/preview-scenarios',opener=session)['templates'])>=8,'内置模板缺失')
            case = 'config:\n  name: self-check\n  base_url: http://127.0.0.1:' + str(port) + """
teststeps:
  - name: health
    request:
      method: GET
      url: /api/health
      timeout: 5
    validate:
      - eq: [status_code, 200]
      - eq: [body.status, UP]
"""
            service = request(port,'/api/services',dict(name='self-check',engine='httprunner',
                              testYaml=case, enabled=False, channelIds=[]), opener=session)
            result=request(port,'/api/services/'+service['id']+'/run',{},opener=session)
            require(result['status']=='正常','HttpRunner 用例未通过')
            try:
                fake=urllib.request.Request(f'http://127.0.0.1:{port}/',headers={'Origin':'https://outside.invalid'})
                HTTP.open(fake, timeout=3)
            except urllib.error.HTTPError as exc:
                require(exc.code==403, '入口检查失败')
            else:
                raise RuntimeError('入口未拒绝跨站请求')
        finally:
            child.terminate()
            try: child.wait(8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    print('离线自检通过', flush=True)


def options():
    parser=argparse.ArgumentParser()
    parser.add_argument('--db',choices=['sqlite','mysql'])
    parser.add_argument('--port',type=int)
    parser.add_argument('--allow')
    parser.add_argument('--prometheus')
    parser.add_argument('--yes',action='store_true')
    parser.add_argument('--check',action='store_true')
    parser.add_argument('--upgrade',action='store_true')
    args=parser.parse_args(sys.argv[2:])
    require(not (args.upgrade or args.check) or len(sys.argv)==3,'升级和自检不接受其他参数')
    return args


def configure(args):
    def ask(label, default):
        if args.yes:
            return default
        return input(f'{label} [{default}]：').strip() or default

    db=args.db or ask('数据库 sqlite/mysql','sqlite').lower()
    require(db in ('mysql','sqlite'),'数据库仅支持 mysql、sqlite')
    mysql=None
    if db=='mysql':
        require(not args.yes, 'MySQL 安装请使用交互模式')
        mysql=dict(host=ask('MySQL 主机','127.0.0.1'),port=int(ask('MySQL 端口','3306')),
                   database=ask('已创建的数据库','watchalert'),user=ask('应用账号','watchalert_app'),
                   password=getpass.getpass('MySQL 密码（不回显）：'))
        require(mysql['password'] and 0<mysql['port']<=65535,'请检查 MySQL 端口和密码')
    port=args.port if args.port is not None else int(ask('访问端口','8080'))
    require(1024 <= port <= 65535, '端口范围 1024 到 65535')
    acl=args.allow or ask('允许访问的管理机 IPv4 或 CIDR，多个用逗号分隔','127.0.0.1')
    allowed=[ipaddress.IPv4Network(x.strip(),strict=False) for x in acl.split(',')]
    require(all(n.prefixlen>0 for n in allowed), '请指定可信管理机或管理网段，不能向所有来源开放')
    bind='127.0.0.1' if all(n.is_loopback for n in allowed) else '0.0.0.0'
    if bind!='127.0.0.1':
        print('访问仅限白名单内管理机和本机，远程登录请使用 HTTPS 入口或 SSH 隧道。')
    allowed=list(dict.fromkeys(['127.0.0.1/32']+[str(n) for n in allowed]))
    prom=args.prometheus or ask('Prometheus 根地址，off 表示稍后在页面设置','off')
    if prom!='off':
        url=urllib.parse.urlsplit(prom)
        require(url.scheme in ('http','https') and url.hostname and not url.username and
                not url.password and not url.query and not url.fragment and len(prom)<=2048
                and not any(c.isspace() for c in prom),'请填写合法的 Prometheus 根地址')
        _ = url.port
    with socket.socket() as sock:
        sock.bind((bind,port))
    return mysql,port,bind,allowed,prom


def mysql_connect(cfg):
    import pymysql
    return pymysql.connect(**cfg,charset='utf8mb4',connect_timeout=6,read_timeout=12)


def secret_file(path, data):
    with path.open('x',encoding='utf8') as out:
        os.fchmod(out.fileno(),0o600)
        out.write(data)
    shutil.chown(path,group='watchalert')
    path.chmod(0o640)


def prepare_release():
    require(not (STAGE/'runtime').exists(),'发布包包含重复运行时')
    shutil.copytree(RUNTIME,STAGE/'runtime',symlinks=True)
    STAGE.chmod(0o755)
    for path in STAGE.rglob('*'):
        if not path.is_symlink():
            path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)


def bootstrap(mysql, prom):
    env={'PATH':os.environ['PATH'],'PYTHONUTF8':'1','PYTHONDONTWRITEBYTECODE':'1',
         'WATCH_JOBS':'0','WATCH_PROM_INIT':prom, 'HOME':'/tmp'}
    if mysql:
        env['WATCH_MYSQL_FILE']=str(MYSQL)
    else:
        env['WATCH_SQLITE']=str(BASE/'data/watchtower.sqlite3')
    script="""
import os
from watchtower.db import initialize, transaction
initialize()
if os.environ['WATCH_PROM_INIT'] != 'off':
    with transaction() as db:
        item=db.get('settings','prometheus')
        if not item.get('url') and not item.get('enabled'):
            item.update(enabled=True,url=os.environ['WATCH_PROM_INIT'])
            db.put('settings',item)
"""
    call(LIVE/'runtime/bin/python3.12','-B','-c',script,cwd=LIVE,env=env,
         user='watchalert',group='watchalert',extra_groups=[],umask=0o077)


def print_setup_help():
    print('已有账号请照常登录。首次使用请用 admin 登录，初始密码见部署手册。')
    print('初始密码公开，请先在可信管理机上改密并重新登录，再开放访问。')


def upgrade():
    require(LIVE.is_dir() and not LIVE.is_symlink() and UNIT.is_file(), '未找到 /opt/watch/python 下的现有安装')
    require(ctl('is-active','--quiet','watchalert',check=False).returncode==0,'升级前请确保旧服务正在运行')
    unit=UNIT.read_text()
    require('WorkingDirectory=/opt/watch/python' in unit,'不支持自定义工作目录')
    if CFG.is_file():
        cfg=dict(line.split('=',1) for line in CFG.read_text().splitlines() if '=' in line and not line.startswith('#'))
        port=int(cfg['WATCH_PORT'])
        require('/opt/watch/python/runtime/bin/python3.12' in unit,'不支持自定义服务')
        require(cfg.get('WATCH_MYSQL_FILE')==str(MYSQL) or cfg.get('WATCH_SQLITE')==str(BASE/'data/watchtower.sqlite3'),'无法确认数据库路径')
        dbtype='MySQL' if 'WATCH_MYSQL_FILE' in cfg else 'SQLite'
    else:
        require('Environment=WATCH_MYSQL_FILE=/opt/watch/mysql.json' in unit and '--port 18082' in unit
                and '/opt/watch/.venv/bin/python -m uvicorn watchtower.main:app' in unit,
                '暂不支持这个旧版服务布局')
        require((LIVE/'requirements.txt').read_text()==(STAGE/'requirements.txt').read_text(),
                '旧版环境依赖有变，请按手册升级解释器')
        port,dbtype=18082,'MySQL'
    check_health(port,dbtype)
    folder=BASE/'backups'/('linux-'+STAMP)
    folder.mkdir(mode=0o700,parents=True)
    shutil.copy2(UNIT,folder/UNIT.name)
    for f in (CFG,MYSQL,BASE/'nginx.conf'):
        if f.exists(): shutil.copy2(f,folder/f.name)
    print('升级程序服务，不会备份或修改数据库。正在短暂停服切换版本，应用配置备份目录',folder,flush=True)
    previous=folder/'python'
    try:
        ctl('stop','watchalert')
        LIVE.rename(previous)
        STAGE.rename(LIVE)
        ctl('start','watchalert')
        check_health(port,dbtype)
        require(ctl('is-active','--quiet','watchalert',check=False).returncode==0,'新服务没有运行')
    except BaseException:
        if previous.exists():
            ctl('stop','watchalert')
            if LIVE.exists(): LIVE.rename(folder/'failed')
            previous.rename(LIVE)
        ctl('start','watchalert')
        check_health(port,dbtype)
        print('升级中止，原程序已恢复。升级脚本未备份或回写数据库。',flush=True)
        raise
    print('升级成功，数据库配置与入口配置保持原样。')
    print_setup_help()


def install(settings):
    mysql,port,bind,networks,prom=settings
    if mysql:
        import pymysql
        try:
            with mysql_connect(mysql) as conn,conn.cursor() as cursor:
                cursor.execute('SHOW TABLES')
                require(not cursor.fetchall(),'新装请使用独立空库，已有实例请使用 upgrade.sh')
        except pymysql.err.OperationalError as exc:
            if exc.args and exc.args[0] == 1049:
                raise RuntimeError('MySQL 数据库不存在，请先由 DBA 执行 init_mysql.sql 并为应用账号授权') from None
            raise
    if not shutil.which('useradd'):
        raise RuntimeError('缺少 useradd，请安装 shadow-utils 或 passwd')
    try:
        require(pwd.getpwnam('watchalert').pw_uid != 0, 'watchalert 必须是非特权用户')
    except KeyError:
        call('useradd','--system','--user-group','--no-create-home','--shell',shutil.which('nologin') or '/sbin/nologin','watchalert')
    grp.getgrnam('watchalert')
    BASE.mkdir(mode=0o755,exist_ok=True)
    folder=BASE/'backups'/('failed-'+STAMP)
    added=[]
    try:
        STAGE.rename(LIVE)
        added.append(LIVE)
        info=f'WATCH_BIND={bind}\nWATCH_PORT={port}\nWATCH_ALLOWED={",".join(networks)}\n'
        if mysql:
            secret_file(MYSQL,json.dumps(mysql,ensure_ascii=False))
            added.append(MYSQL)
            info+=f'WATCH_MYSQL_FILE={MYSQL}\n'
        else:
            data=BASE/'data'
            data.mkdir(mode=0o700)
            shutil.chown(data,user='watchalert',group='watchalert')
            added.append(data)
            info+=f'WATCH_SQLITE={data}/watchtower.sqlite3\n'
        secret_file(CFG,info)
        added.append(CFG)
        bootstrap(mysql,prom)
        with UNIT.open('x') as f:
            added.append(UNIT)
            f.write((PACKAGE/'watchalert.service.in').read_text())
        ctl('daemon-reload')
        ctl('enable','watchalert.service')
        ctl('start','watchalert.service')
        check_health(port,'MySQL' if mysql else 'SQLite')
        ctl('is-active','--quiet','watchalert')
    except BaseException:
        folder.mkdir(mode=0o700,parents=True)
        if UNIT in added:
            ctl('stop','watchalert.service',check=False)
            ctl('disable','watchalert.service',check=False)
        for f in reversed(added):
            if f.exists(): f.rename(folder/f.name)
        if UNIT in added: ctl('daemon-reload',check=False)
        print('安装中止，已保留本次安装文件于',folder,'。若已初始化 MySQL，请检查新库后再试。')
        raise
    print('安装成功，数据库为', 'MySQL' if mysql else 'SQLite')
    print('页面地址',f'http://{"127.0.0.1" if bind=="127.0.0.1" else "服务器IPv4"}:{port}/')
    print('授权来源',','.join(networks),'。入口配置见',CFG)
    print_setup_help()
    print('请在页面测试 Prometheus 连接。日志命令 journalctl -u watchalert -n 60')


def main():
    args=options()
    if not args.check and not args.upgrade:
        occupied=any(f.exists() or f.is_symlink() for f in (LIVE,MYSQL,BASE/'data',UNIT,CFG))
        require(not occupied and not BASE.is_symlink(),'检测到现有安装或数据目录，请核对后使用 sudo bash upgrade.sh')
        require(not subprocess.run(['systemctl','show','watchalert.service','-p','FragmentPath'],
                capture_output=True,text=True).stdout.partition('=')[2].strip(),'已存在 watchalert 服务')
        settings=configure(args)
    stage_and_test()
    if args.check: return
    import site
    site.addsitedir(str(RUNTIME/'lib/python3.12/site-packages'))
    prepare_release()
    if args.upgrade: upgrade()
    else: install(settings)


if __name__=='__main__':
    try: main()
    except KeyboardInterrupt: sys.exit('已中断')
    except Exception as exc: sys.exit('安装未完成，'+str(exc))
