"""Read-only Derimeshi attendance comparison. No shift writes."""
import calendar
import json
import os
import re
import urllib.request
from datetime import date, datetime
from zoneinfo import ZoneInfo
from flask import abort, g, request, render_template
from branches import branch_id

BRIDGE_URL = 'https://derimeshi-cham-cong.velvetbean512.chatgpt.site/api/schedule/actual'
JST = ZoneInfo('Asia/Tokyo')
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def read_actual(month, token):
    if not re.fullmatch(r'[a-f0-9]{64}', token or ''):
        raise RuntimeError('Attendance integration not configured')
    req = urllib.request.Request(BRIDGE_URL+'?month='+month, headers={'X-Attendance-Bridge':token,'Accept':'application/json'})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=5) as response:
        raw=response.read(1_000_001)
    if len(raw)>1_000_000:
        raise ValueError('Response too large')
    data=json.loads(raw)
    if data.get('month')!=month or type(data.get('configured')) is not bool or not isinstance(data.get('records'),list):
        raise ValueError('Unexpected attendance response')
    for row in data['records']:
        if type(row.get('staff_id')) is not int or not isinstance(row.get('date'),str) or not row['date'].startswith(month+'-') or type(row.get('complete')) is not bool:
            raise ValueError('Invalid attendance row')
        for key in ('minutes','break_minutes','night'):
            if type(row.get(key)) is not int or row[key]<0:
                raise ValueError('Invalid attendance minutes')
        if type(row.get('start')) is not int or (row.get('end') is not None and type(row['end']) is not int):
            raise ValueError('Invalid attendance timestamp')
    return data

def time_label(ts):
    return datetime.fromtimestamp(ts/1000,JST).strftime('%m/%d %H:%M') if ts is not None else 'Chưa tan ca'

def duration(minutes):
    return f'{minutes//60}h{minutes%60:02d}' if minutes is not None else '—'

def install_attendance_view(app, connect, planned_hours):
    @app.get('/attendance-actual')
    def attendance_actual():
        if not getattr(g,'manager',None) or branch_id()!=2:
            abort(403)
        month=request.args.get('month') or datetime.now(JST).strftime('%Y-%m')
        if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])',month):
            abort(400)
        year,mon=map(int,month.split('-'))
        if not 2000<=year<=2099:
            abort(400)
        first=date(year,mon,1).isoformat()
        last=date(year,mon,calendar.monthrange(year,mon)[1]).isoformat()
        c=connect()
        try:
            staff=c.execute('SELECT id,name,active FROM staff WHERE branch_id=%s ORDER BY sort_order,id',(2,)).fetchall()
            planned=c.execute('SELECT s.id AS person_id,sh.work_date,sh.start,sh."end",sh.break_start,sh.break_end,sh.break2_start,sh.break2_end,sh.break_min FROM shifts sh JOIN staff s ON s.id=sh.staff_id WHERE s.branch_id=%s AND sh.work_date BETWEEN %s AND %s AND COALESCE(sh.is_kibo,0)=0',(2,first,last)).fetchall()
        finally:
            c.close()
        error=None
        try:
            data=read_actual(month,os.environ.get('DERIMESHI_ATTENDANCE_TOKEN',''))
            if not data['configured']:
                error='App chấm công chưa được Tencho thiết lập. Chưa có dữ liệu thực tế.'
            records=data['records']
        except Exception:
            error='Chưa lấy được giờ thực tế. Lịch xếp ca vẫn giữ nguyên. Hãy tải lại sau.'
            records=[]
        # Source identifiers are mapped only to the verified branch's staff.
        by_staff={s['id']:s for s in staff}
        plans={(r['person_id'],r['work_date']):r for r in planned if r['person_id'] in by_staff}
        actual={}
        for r in records:
            if r['staff_id'] in by_staff:
                actual.setdefault((r['staff_id'],r['date']),[]).append(r)
        sections=[]
        for person in staff:
            sid=person['id'];days=sorted({k[1] for k in plans if k[0]==sid}|{k[1] for k in actual if k[0]==sid})
            if not person['active'] and not days:continue
            rows=[];plan_total=actual_total=night_total=0
            for day in days:
                plan=plans.get((sid,day));has_plan=bool(plan and plan['start'] and plan['end'])
                pmin=round(planned_hours(plan)*60) if has_plan else None
                a=actual.get((sid,day),[]);complete=[r for r in a if r['complete']]
                amin=sum(r['minutes'] for r in complete) if complete else None
                if pmin is not None:plan_total+=pmin
                if amin is not None:actual_total+=amin
                night_total+=sum(r['night'] for r in complete)
                rows.append({'day':day,'plan':f"{plan['start']} – {plan['end']}" if has_plan else '—',
                     'plan_m':pmin,'actual':a,'actual_m':amin,'delta':amin-pmin if amin is not None and pmin is not None and all(r['complete'] for r in a) else None})
            sections.append({'person':person,'rows':rows,'plan_total':plan_total,'actual_total':actual_total,'night_total':night_total})
        return render_template('attendance_actual.html',month=month,sections=sections,error=error,configured=not error,time_label=time_label,duration=duration)
