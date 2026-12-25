from datetime import datetime
from zoneinfo import ZoneInfo
from test_branches import env, tenants, BASE
from attendance_view import install_attendance_view
import attendance_view
def planned_hours(p):
    if not p or not p['start'] or not p['end']:return 0
    a,b=(int(p['start'][:2])*60+int(p['start'][3:]),int(p['end'][:2])*60+int(p['end'][3:]))
    return (b-a)/60
def test_actual_branch_read_only(tenants,monkeypatch):
    app,client,raw=tenants
    import test_kibo_deadlines
    from test_kibo_deadlines import Connection
    jst=ZoneInfo('Asia/Tokyo')
    def ms(d):return int(datetime.fromisoformat(d).replace(tzinfo=jst).timestamp()*1000)
    monkeypatch.setattr(attendance_view,'read_actual',lambda m,t:{'configured':True,'records':[{'staff_id':2,'date':'2026-11-09','start':ms('2026-11-09T12:05'),'end':ms('2026-11-09T17:05'),'minutes':300,'break_minutes':0,'night':0,'complete':True},{'staff_id':1,'date':'2026-11-09','start':ms('2026-11-09T13:11'),'end':None,'minutes':0,'break_minutes':0,'night':0,'complete':False}]})
    install_attendance_view(app,lambda:Connection(raw),planned_hours)
    r=client.get('/attendance-actual?branch=2&month=2026-11',base_url=BASE)
    assert r.status_code==200 and 'Deli Staff' in r.text and '12:05' in r.text and '13:11' not in r.text
    assert '5h00' in r.text and '+0 phút' in r.text
    assert client.get('/attendance-actual?branch=1&month=2026-11',base_url=BASE).status_code==403
    assert client.get('/?branch=2&week=2026-11-09',base_url=BASE).text.count('Giờ thực tế')==1
    assert 'Giờ thực tế' not in client.get('/?branch=1&week=2026-11-09',base_url=BASE).text
    no=app.test_client().get('/attendance-actual?branch=2',base_url=BASE)
    assert no.status_code in (302,401,403)
    assert raw.execute('SELECT start FROM shifts WHERE staff_id=2').fetchone()[0]=='12:00'

def test_actual_correction_export_and_branch_security(tenants,monkeypatch):
    from test_kibo_deadlines import Connection
    from test_branches import HEADERS
    app,client,raw=tenants
    def ms(d):return int(datetime.fromisoformat(d).replace(tzinfo=ZoneInfo('Asia/Tokyo')).timestamp()*1000)
    start=ms('2026-11-09T12:05:00');end=ms('2026-11-09T17:05:00')
    record={'staff_id':2,'date':'2026-11-09','start':start,'end':end,'minutes':300,'break_minutes':0,'night':0,'complete':True,'events':[{'id':41,'kind':'in','at':start,'original':start,'corrected':False},{'id':42,'kind':'out','at':end,'original':end,'corrected':False}]}
    monkeypatch.setenv('DERIMESHI_ATTENDANCE_WRITE_TOKEN','b'*64)
    monkeypatch.setattr(attendance_view,'read_actual',lambda m,t:{'configured':True,'records':[record,dict(record,staff_id=1)]})
    calls=[]
    def write(p,t):calls.append(p);return {'ok':True,'changed':1}
    monkeypatch.setattr(attendance_view,'write_actual',write)
    install_attendance_view(app,lambda:Connection(raw),planned_hours)
    req='/attendance-actual?branch=2&month=2026-11'
    page=client.get(req,base_url=BASE)
    assert page.status_code==200 and 'Sửa ca' in page.text and 'Lưu thay đổi' in page.text and 'Xuất CSV / Excel' in page.text
    csv=client.get(req+'&export=csv&staff=2',base_url=BASE)
    assert csv.status_code==200 and 'attachment' in csv.headers['Content-Disposition'] and 'Deli Staff' in csv.text and 'Lân' not in csv.text
    assert client.get(req+'&export=csv&staff=1',base_url=BASE).status_code==404
    payload={'staff_id':2,'date':'2026-11-09','reason':'Giờ bấm sai','edits':[{'id':41,'expected':start,'time':'2026-11-09T12:00:00'}]}
    route='/attendance-actual/correct?branch=2'
    assert client.post(route,json=payload,base_url=BASE).status_code==403
    assert client.post(route,json=dict(payload,staff_id=1),headers=HEADERS,base_url=BASE).status_code==403
    assert app.test_client().post(route,json=payload,headers=HEADERS,base_url=BASE).status_code in (401,403)
    assert client.post(route.replace('branch=2','branch=1'),json=payload,headers=HEADERS,base_url=BASE).status_code==403
    assert client.post(route,json=payload,headers=HEADERS,base_url=BASE).status_code==200
    assert len(calls)==1 and calls[0]['actor']==1 and calls[0]['edits'][0]['at']==ms('2026-11-09T12:00:00')
    assert raw.execute('SELECT start FROM shifts WHERE staff_id=2').fetchone()[0]=='12:00'
