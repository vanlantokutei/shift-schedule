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
