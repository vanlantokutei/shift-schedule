"""Private recipe handbook for Tsukiji, using existing LINE and manager identity."""
import base64
import gzip
import logging
import os
import re
import threading
import time
from pathlib import Path
from urllib.request import Request, urlopen
from flask import abort, g, redirect, render_template, request, Response, session, url_for
from line_branches import branch_number, branch_scope, BOT_IDS

ENV = 'BETOYA_RECIPES_HTML_GZIP_B64'
PREVIEW_ENV = 'BETOYA_RECIPES_PREVIEW_HTML_GZIP_B64'
MENU_NAME = 'Betoya Tsukiji - Recipes v1'
MENU_PATH = Path(__file__).parent / 'static/line/recipe-rich-menu.png'
BOUNDS = [(0,0,1250,562), (1250,0,1250,562), (0,562,1250,562), (1250,562,1250,562), (0,1124,2500,562)]
log = logging.getLogger('gunicorn.error')


def quadrants(menu):
    """Only migrate a four-quadrant default. Never guess mappings."""
    areas = menu.get('areas', [])
    w, h = menu['size']['width'], menu['size']['height']
    if len(areas) != 4 or w <= 0 or h <= 0:
        raise ValueError('Menu hiện tại không phải bố cục 4 ô.')
    result = {}
    for area in areas:
        b = area['bounds']
        column = int((b['x'] + b['width']/2) >= w/2)
        row = int((b['y'] + b['height']/2) >= h/2)
        if (abs(b['x']/w-column/2) > .04 or abs(b['y']/h-row/2) > .04
                or abs(b['width']/w-.5) > .06 or abs(b['height']/h-.5) > .06):
            raise ValueError('Bố cục menu đã khác ảnh 4 ô; không thay đổi.')
        idx = row*2+column
        action = area.get('action')
        if idx in result or not isinstance(action, dict) or action.get('type') not in {'uri','message','postback','richmenuswitch'}:
            raise ValueError('Không xác định được đủ 4 nút cũ.')
        result[idx] = action
    if len(result) != 4:
        raise ValueError('Không xác định được đủ 4 nút cũ.')
    return [result[i] for i in range(4)]


def menu_payload(old, recipe_uri):
    actions = quadrants(old) + [{'type': 'uri', 'label': 'Công thức nấu ăn', 'uri': recipe_uri}]
    return {'size': {'width': 2500,'height':1686}, 'selected': bool(old.get('selected', True)),
            'name': MENU_NAME, 'chatBarText': old.get('chatBarText') or 'メニュー',
            'areas': [{'bounds': dict(zip(('x','y','width','height'), b)), 'action': a}
                      for b,a in zip(BOUNDS,actions)]}


def install_recipe_handbook(app):
    service = app.extensions['line_schedule']
    from line_schedule import line_request

    def recipe_uri(c):
        config = c.execute('SELECT channel_id,liff_id FROM line_identity_config WHERE id=1').fetchone()
        if not config or not config['channel_id'] or not re.fullmatch(r'[0-9]+-[A-Za-z0-9_-]+',config['liff_id'] or ''):
            return None
        return 'https://liff.line.me/' + config['liff_id'] + '?view=recipes&branch=1'

    @app.get('/staff/recipes')
    def staff_recipe_handbook():
        if branch_number() != 1:
            abort(403)
        authorized = bool(getattr(g,'manager',None))
        with service.connect() as c:
            uid = session.get('line_staff_user')
            if not authorized and uid and session.get('line_staff_exp',0)>time.time():
                authorized = bool(c.execute('''SELECT s.id FROM line_staff_links l
                    JOIN staff s ON s.id=l.staff_id WHERE l.line_user_id=%s AND s.active=1 AND s.branch_id=1''',
                    (uid,)).fetchone())
            if not authorized:
                return render_template('recipe_login.html', liff_url=recipe_uri(c)), 401
        # The full catalog is private and stored in bounded private service
        # configuration chunks, separate from the earlier handbook and preview.
        values = [os.environ.get(ENV,'')]
        book = request.args.get('book')
        if book != 'all':
            values.insert(0, os.environ.get(PREVIEW_ENV,''))
            if book != 'preview':
                try:
                    count = int(os.environ.get('BETOYA_RECIPES_CATALOG_CHUNKS','0'))
                    if 1 <= count <= 30:
                        packed = ''.join(os.environ['BETOYA_RECIPES_CATALOG_%02d' % i]
                                         for i in range(1,count+1))
                        if 0 < len(packed) <= 1_800_000:
                            values.insert(0, packed)
                except (ValueError,KeyError):
                    pass
        data = None
        for value in values:
            try:
                candidate = gzip.decompress(base64.b64decode(value,validate=True))
                if not candidate or len(candidate)>2_000_000:
                    raise ValueError()
                data = candidate
                break
            except (ValueError,OSError,EOFError):
                continue
        if data is None:
            abort(503,description='Sổ tay công thức đang được cập nhật.')
        response = Response(data,mimetype='text/html')
        response.headers['Cache-Control']='private, no-store'
        response.headers['Content-Security-Policy']="default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        return response

    def apply_menu(automatic=False):
        # Execute only for the explicitly selected Tsukiji bot. An advisory
        # lock prevents competing app instances from setting another default.
        with branch_scope({'id':1,'name':'ベト屋築地店'}),service.connect() as c:
            c.execute('SELECT pg_advisory_xact_lock(%s)',(72906718,))
            uri=recipe_uri(c)
            if not uri or not os.environ.get(ENV):
                raise ValueError('Chưa cấu hình sổ tay hoặc LINE Login.')
            token=service.credentials(service.config(c)).get('token')
            if not token or line_request(token,'/info').get('basicId')!=BOT_IDS[1]:
                raise ValueError('Không xác nhận đúng tài khoản LINE của Tsukiji.')
            current=line_request(token,'/user/all/richmenu').get('richMenuId')
            if not current:
                raise ValueError('Không tìm thấy menu mặc định qua LINE API.')
            old=line_request(token,'/richmenu/'+current)
            if old.get('name')==MENU_NAME:
                return 'Menu công thức đã được kích hoạt.'
            payload=menu_payload(old,uri)
            # Auto-apply at most once: retain created menus for review/rollback.
            if automatic and any(m.get('name')==MENU_NAME for m in line_request(token,'/richmenu/list').get('richmenus',[])):
                return 'Menu công thức đã tồn tại; không tự ghi đè menu hiện tại.'
            created=line_request(token,'/richmenu',payload).get('richMenuId')
            if not created or not re.fullmatch(r'richmenu-[a-f0-9]+',created):
                raise ValueError('LINE chưa trả về ID menu mới.')
            req=Request('https://api-data.line.me/v2/bot/richmenu/'+created+'/content',
                    data=MENU_PATH.read_bytes(),headers={'Authorization':'Bearer '+token,'Content-Type':'image/png'},method='POST')
            with urlopen(req,timeout=20) as r:
                if not 200<=r.status<300:
                    raise ValueError('Không tải được ảnh menu.')
            if line_request(token,'/user/all/richmenu').get('richMenuId')!=current:
                raise ValueError('Menu vừa được thay đổi; không ghi đè.')
            line_request(token,'/user/all/richmenu/'+created,{})
            if line_request(token,'/user/all/richmenu').get('richMenuId')!=created:
                raise ValueError('Chưa xác nhận được menu mới.')
            return 'Đã kích hoạt menu 5 ô, giữ nguyên 4 thao tác cũ.'

    @app.route('/admin/recipes/menu',methods=['GET','POST'])
    def recipe_menu_settings():
        if not g.manager or g.manager['role']!='owner' or branch_number()!=1:
            abort(403)
        notice=None
        if request.method=='POST':
            try:
                notice=apply_menu()
            except ValueError as e:
                notice=str(e)
            except Exception:
                notice='Không thể cập nhật menu LINE. Menu cũ được giữ lại nếu chưa kích hoạt.'
        with service.connect() as c:
            uri=recipe_uri(c)
        return render_template('recipe_menu_settings.html',notice=notice,liff_url=uri)

    if os.environ.get('BETOYA_APPLY_RECIPE_MENU')=='yes':
        def run():
            try:
                log.info('BETOYA_RECIPE_MENU: %s',apply_menu(automatic=True))
            except ValueError as e:
                log.warning('BETOYA_RECIPE_MENU: %s',str(e))
            except RuntimeError as e:
                log.warning('BETOYA_RECIPE_MENU: LINE API unavailable (%s)',str(e))
            except Exception:
                log.warning('BETOYA_RECIPE_MENU: activation could not be verified; inspect owner settings.')
        threading.Thread(target=run,name='recipe-rich-menu',daemon=True).start()
