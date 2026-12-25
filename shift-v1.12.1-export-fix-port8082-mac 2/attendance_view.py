"""Derimeshi attendance comparison and audited time corrections. No planned shift writes."""
import calendar
import csv
import io
import urllib.error
import json
import os
import re
import urllib.request
from datetime import date, datetime
from zoneinfo import ZoneInfo
from flask import abort, g, request, render_template, jsonify, Response
from branches import branch_id

BRIDGE_URL = 'https://derimeshi-cham-cong.velvetbean512.chatgpt.site/api/schedule/actual'
WRITE_URL = BRIDGE_URL.rsplit("/",1)[0]+"/correct"
EVENT_LABELS = {"in":"Vào ca","out":"Tan ca","break_start":"Bắt đầu nghỉ","break_end":"Kết thúc nghỉ"}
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
        events=row.get('events',[])
        if not isinstance(events,list) or any(type(e.get('id')) is not int or type(e.get('at')) is not int or e.get('kind') not in EVENT_LABELS or type(e.get('original')) is not int for e in events):
            raise ValueError('Invalid attendance events')
    return data

def write_actual(payload, token):
    if not re.fullmatch(r'[a-f0-9]{64}', token or ''):
        raise RuntimeError('Chưa cấu hình quyền sửa giờ.')
    req=urllib.request.Request(WRITE_URL, data=json.dumps(payload).encode(),headers={'X-Attendance-Write':token,'Content-Type':'application/json','Accept':'application/json'},method='POST')
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=10) as response:
            return json.loads(response.read(10000))
    except urllib.error.HTTPError as exc:
        if exc.code in (400,403,404,409,413):
            raise ValueError(json.loads(exc.read(10000)).get('error','Không thể lưu giờ.')) from None
        raise

def dt_local(ts):
    return datetime.fromtimestamp(ts/1000,JST).strftime('%Y-%m-%dT%H:%M:%S')

def csv_value(v):
    s=str(v or '')
    return "'"+s if s.startswith(('=','+','-','@','\t','\r')) else s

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
        if request.args.get('export')=='csv':
            if error: return jsonify(ok=False,error=error),409
            person_filter=request.args.get('staff',type=int)
            if person_filter is not None and person_filter not in by_staff:abort(404)
            output=io.StringIO(newline='')
            writer=csv.writer(output)
            writer.writerow(['Nhân viên','Ngày','Ca đã xếp','Giờ xếp (phút)','Giờ vào thực tế','Giờ tan thực tế','Các lần chấm công','Nghỉ (phút)','Giờ làm đã chốt (phút)','Giờ đêm (phút)','Chênh lệch (phút)','Trạng thái'])
            for s in sections:
                if person_filter is not None and s['person']['id']!=person_filter:continue
                for r in s['rows']:
                    actual=r['actual']
                    event_text=' | '.join(EVENT_LABELS[e['kind']]+' '+dt_local(e['at']).replace('T',' ')+(' (đã sửa)' if e.get('corrected') else '') for a in actual for e in a.get('events',[]))
                    writer.writerow([csv_value(s['person']['name']),r['day'],r['plan'],r['plan_m'] if r['plan_m'] is not None else '',
                      ' | '.join(dt_local(a['start']).replace('T',' ') for a in actual),' | '.join(dt_local(a['end']).replace('T',' ') if a['end'] is not None else '' for a in actual),event_text,
                      sum(a['break_minutes'] for a in actual) if actual else '',r['actual_m'] if r['actual_m'] is not None else '',sum(a['night'] for a in actual if a['complete']) if actual else '',
                      r['delta'] if r['delta'] is not None else '', 'Chưa chấm' if not actual else 'Hoàn tất' if all(a['complete'] for a in actual) else 'Chưa hoàn tất'])
            suffix=f'-staff-{person_filter}' if person_filter is not None else ''
            return Response('\ufeff'+output.getvalue(),mimetype='text/csv',headers={'Content-Disposition':f'attachment; filename="derimeshi-attendance-{month}{suffix}.csv"','Cache-Control':'no-store, private'})
        return render_template('attendance_actual.html',month=month,sections=sections,error=error,configured=not error,time_label=time_label,duration=duration,dt_local=dt_local,event_labels=EVENT_LABELS,can_edit=bool(os.environ.get('DERIMESHI_ATTENDANCE_WRITE_TOKEN')))

    @app.post('/attendance-actual/correct')
    def attendance_actual_correct():
        if not getattr(g,'manager',None) or branch_id()!=2:abort(403)
        body=request.get_json(silent=True)
        if not isinstance(body,dict):return jsonify(ok=False,error='Yêu cầu không hợp lệ.'),400
        sid=body.get('staff_id')
        if type(sid) is not int or sid<1:return jsonify(ok=False,error='Nhân viên không hợp lệ.'),400
        with connect() as c:
            if not c.execute('SELECT id FROM staff WHERE id=%s AND branch_id=%s',(sid,2)).fetchone():abort(403)
        edits=body.get('edits')
        reason=body.get('reason')
        day=body.get('date')
        if not isinstance(edits,list) or not 1<=len(edits)<=30 or not isinstance(reason,str) or not 3<=len(reason.strip())<=300 or not isinstance(day,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',day):
            return jsonify(ok=False,error='Nhập giờ và lý do sửa.'),400
        values=[]
        try:
            for item in edits:
                if type(item.get('id')) is not int or type(item.get('expected')) is not int or not isinstance(item.get('time'),str):raise ValueError()
                dt=datetime.fromisoformat(item['time'])
                if dt.tzinfo is not None:raise ValueError()
                values.append({'id':item['id'],'expected':item['expected'],'at':int(dt.replace(tzinfo=JST).timestamp()*1000)})
        except (AttributeError,ValueError,TypeError,OverflowError):
            return jsonify(ok=False,error='Giờ sửa không hợp lệ.'),400
        try:
            result=write_actual({'staff_id':sid,'date':day,'reason':reason.strip(),'actor':int(g.manager['id']),'edits':values},os.environ.get('DERIMESHI_ATTENDANCE_WRITE_TOKEN',''))
            if result.get('ok') is not True:raise RuntimeError('Không nhận được xác nhận.')
            return jsonify(ok=True,changed=result['changed'])
        except ValueError as exc:
            return jsonify(ok=False,error=str(exc)),409
        except Exception:
            return jsonify(ok=False,error='Chưa xác nhận được việc lưu. Tải lại để kiểm tra trước khi thử lại.'),503
