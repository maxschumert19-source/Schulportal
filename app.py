from flask import (Flask, render_template, render_template_string, request, redirect,
                   url_for, session, abort, flash, get_flashed_messages)
import sqlite3, os, secrets, html
from flask import g, has_request_context
from functools import wraps
from datetime import date, timedelta
from werkzeug.security import generate_password_hash, check_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "schulportal.db")
app = Flask(__name__)
app.secret_key = os.environ.get("SCHULPORTAL_SECRET") or secrets.token_urlsafe(48)
# Make the flash helper explicitly available to every inline Jinja template.
app.jinja_env.globals["get_flashed_messages"] = get_flashed_messages

def db():
    if has_request_context():
        if "db_connection" not in g:
            c = sqlite3.connect(DB_PATH, timeout=30)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=30000")
            g.db_connection = c
        return g.db_connection
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=30000")
    return c

@app.teardown_appcontext
def close_db_connection(error=None):
    c = g.pop("db_connection", None)
    if c is not None:
        if error is not None:
            c.rollback()
        c.close()

def columns(c, table):
    return {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}

def add_column(c, table, name, definition):
    if name not in columns(c, table):
        c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

def init_db():
    # WAL plus a busy timeout reduces transient "database is locked" errors.
    setup = sqlite3.connect(DB_PATH, timeout=30)
    try:
        setup.execute("PRAGMA journal_mode=WAL")
        setup.execute("PRAGMA busy_timeout=30000")
    finally:
        setup.close()
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS schools(
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
          city TEXT DEFAULT '', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
          password_hash TEXT NOT NULL, role TEXT NOT NULL,
          display_name TEXT NOT NULL, class_name TEXT
        );
        CREATE TABLE IF NOT EXISTS grades(
          id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          subject TEXT NOT NULL, title TEXT NOT NULL, grade REAL NOT NULL,
          weight REAL NOT NULL DEFAULT 1, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS attendance(
          id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          lesson_date TEXT NOT NULL, subject TEXT NOT NULL, status TEXT NOT NULL, note TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS assessments(
          id INTEGER PRIMARY KEY AUTOINCREMENT, class_name TEXT NOT NULL, subject TEXT NOT NULL,
          title TEXT NOT NULL, assessment_date TEXT NOT NULL, kind TEXT NOT NULL,
          announced INTEGER NOT NULL DEFAULT 1, description TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS lessons(
          id INTEGER PRIMARY KEY AUTOINCREMENT, class_name TEXT NOT NULL, lesson_date TEXT NOT NULL,
          subject TEXT NOT NULL, topic TEXT NOT NULL, homework TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS messages(
          id INTEGER PRIMARY KEY AUTOINCREMENT, class_name TEXT NOT NULL, title TEXT NOT NULL,
          body TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS homework_tasks(
          id INTEGER PRIMARY KEY AUTOINCREMENT, school_id INTEGER NOT NULL,
          class_name TEXT NOT NULL, subject TEXT NOT NULL, title TEXT NOT NULL,
          due_date TEXT NOT NULL, description TEXT DEFAULT '', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS homework_checks(
          id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL REFERENCES homework_tasks(id) ON DELETE CASCADE,
          student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          status TEXT NOT NULL DEFAULT 'Offen', note TEXT DEFAULT '',
          UNIQUE(task_id, student_id)
        );
        CREATE TABLE IF NOT EXISTS material_items(
          id INTEGER PRIMARY KEY AUTOINCREMENT, school_id INTEGER NOT NULL,
          class_name TEXT NOT NULL, subject TEXT NOT NULL, title TEXT NOT NULL,
          description TEXT DEFAULT '', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS timetable_entries(id INTEGER PRIMARY KEY AUTOINCREMENT, school_id INTEGER NOT NULL, class_name TEXT NOT NULL, weekday INTEGER NOT NULL, period INTEGER NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL, subject TEXT NOT NULL, teacher TEXT DEFAULT '', room TEXT DEFAULT '', note TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS timetable_substitutions(
          id INTEGER PRIMARY KEY AUTOINCREMENT, school_id INTEGER NOT NULL,
          entry_id INTEGER NOT NULL REFERENCES timetable_entries(id) ON DELETE CASCADE,
          lesson_date TEXT NOT NULL, substitute_teacher_id INTEGER,
          substitute_teacher TEXT DEFAULT '', substitute_room TEXT DEFAULT '',
          cancelled INTEGER NOT NULL DEFAULT 0, note TEXT DEFAULT '',
          UNIQUE(entry_id, lesson_date)
        );
        CREATE TABLE IF NOT EXISTS school_events(
          id INTEGER PRIMARY KEY AUTOINCREMENT, school_id INTEGER NOT NULL,
          title TEXT NOT NULL, event_date TEXT NOT NULL, event_type TEXT NOT NULL DEFAULT 'Termin',
          class_name TEXT DEFAULT '', description TEXT DEFAULT '', created_by INTEGER
        );
        CREATE TABLE IF NOT EXISTS material_checks(
          id INTEGER PRIMARY KEY AUTOINCREMENT, material_id INTEGER NOT NULL REFERENCES material_items(id) ON DELETE CASCADE,
          student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          status TEXT NOT NULL DEFAULT 'Nicht dabei', note TEXT DEFAULT '',
          UNIQUE(material_id, student_id)
        );
        """)
        add_column(c, "timetable_entries", "teacher_id", "INTEGER")
        add_column(c, "timetable_entries", "week_type", "TEXT NOT NULL DEFAULT 'A'")
        add_column(c, "users", "must_change_password", "INTEGER NOT NULL DEFAULT 0")
        # Migration: older prototype limited roles to teacher/student.
        # Rebuild that table so the platform-admin role is allowed while preserving account rows.
        users_sql = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
        if users_sql and "check(rolein('teacher','student'))" in (users_sql["sql"] or "").replace(" ", "").lower():
            c.execute("PRAGMA foreign_keys=OFF")
            c.execute("""CREATE TABLE users_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL,
                display_name TEXT NOT NULL,
                class_name TEXT
            )""")
            c.execute("INSERT INTO users_new(id,username,password_hash,role,display_name,class_name) SELECT id,username,password_hash,role,display_name,class_name FROM users")
            c.execute("DROP TABLE users")
            c.execute("ALTER TABLE users_new RENAME TO users")
            c.execute("PRAGMA foreign_keys=ON")

        # Migration: add school ownership to existing tables without deleting old data.
        for table in ("users", "grades", "attendance", "assessments", "lessons", "messages"):
            add_column(c, table, "school_id", "INTEGER")
        # Additional detail fields for the expanded gradebook and attendance register.
        add_column(c, "grades", "kind", "TEXT NOT NULL DEFAULT 'Sonstiges'")
        add_column(c, "attendance", "reason_category", "TEXT NOT NULL DEFAULT ''")
        c.execute("CREATE TABLE IF NOT EXISTS school_classes(id INTEGER PRIMARY KEY AUTOINCREMENT, school_id INTEGER NOT NULL, name TEXT NOT NULL, UNIQUE(school_id,name))")
        c.execute("""CREATE TABLE IF NOT EXISTS parent_links(
            parent_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            PRIMARY KEY(parent_id, student_id),
            CHECK(parent_id <> student_id)
        )""")
        c.execute("CREATE TABLE IF NOT EXISTS subjects(id INTEGER PRIMARY KEY AUTOINCREMENT, school_id INTEGER NOT NULL, name TEXT NOT NULL, UNIQUE(school_id,name))")
        c.execute("CREATE TABLE IF NOT EXISTS subject_rules(id INTEGER PRIMARY KEY AUTOINCREMENT, school_id INTEGER NOT NULL, subject TEXT NOT NULL, grading_mode TEXT NOT NULL DEFAULT 'grades', oral_weight REAL NOT NULL DEFAULT 1, test_weight REAL NOT NULL DEFAULT 1, work_weight REAL NOT NULL DEFAULT 2, exam_weight REAL NOT NULL DEFAULT 3, UNIQUE(school_id,subject))")

        school = c.execute("SELECT id FROM schools ORDER BY id LIMIT 1").fetchone()
        if not school:
            cur = c.execute("INSERT INTO schools(name,city,created_at) VALUES(?,?,?)",
                            ("Meine Demo-Schule", "Demo-Ort", date.today().isoformat()))
            school_id = cur.lastrowid
        else:
            school_id = school["id"]

        # Assign legacy records to the first school.
        for table in ("users", "grades", "attendance", "assessments", "lessons", "messages"):
            c.execute(f"UPDATE {table} SET school_id=? WHERE school_id IS NULL", (school_id,))
        c.execute("INSERT OR IGNORE INTO school_classes(school_id,name) SELECT ?, class_name FROM users WHERE class_name IS NOT NULL AND class_name<>''", (school_id,))
        c.execute("INSERT OR IGNORE INTO subjects(school_id,name) SELECT ?, subject FROM grades WHERE subject<>''", (school_id,))
        c.execute("INSERT OR IGNORE INTO subjects(school_id,name) SELECT ?, subject FROM lessons WHERE subject<>''", (school_id,))
        c.execute("INSERT OR IGNORE INTO subjects(school_id,name) SELECT ?, subject FROM assessments WHERE subject<>''", (school_id,))

        # Existing demo data remains usable. Add a global platform admin once.
        admin = c.execute("SELECT id FROM users WHERE username='admin'").fetchone()
        if not admin:
            c.execute("INSERT INTO users(username,password_hash,role,display_name,class_name,school_id) VALUES(?,?,?,?,?,?)",
                      ("admin", generate_password_hash("Admin123!"), "admin", "Plattform-Administrator", None, None))
        # Add demo teacher/student only if this is a fresh database.
        if c.execute("SELECT COUNT(*) n FROM users WHERE role IN ('teacher','student')").fetchone()["n"] == 0:
            c.execute("INSERT INTO users(username,password_hash,role,display_name,class_name,school_id) VALUES(?,?,?,?,?,?)",
                      ("lehrer", generate_password_hash("Lehrer123!"), "teacher", "Demo-Lehrkraft", None, school_id))
            c.execute("INSERT INTO users(username,password_hash,role,display_name,class_name,school_id) VALUES(?,?,?,?,?,?)",
                      ("schueler", generate_password_hash("Schueler123!"), "student", "Alex Beispiel", "8a", school_id))
            c.execute("INSERT OR IGNORE INTO school_classes(school_id,name) VALUES(?,?)", (school_id, "8a"))

def csrf():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(24)
    return session["_csrf"]

@app.context_processor
def globals_for_templates():
    return {"csrf": csrf, "today": date.today().isoformat()}

@app.before_request
def csrf_guard():
    if request.method == "POST":
        submitted = request.form.get("_csrf", "")
        expected = session.get("_csrf", "")
        if not submitted or not expected or not secrets.compare_digest(submitted, expected):
            abort(400, "Sicherheitsprüfung fehlgeschlagen. Bitte die Seite neu laden und erneut versuchen.")

def current_user():
    if not session.get("uid"):
        return None
    return db().execute("SELECT * FROM users WHERE id=?", (session["uid"],)).fetchone()

def login_required(fn):
    @wraps(fn)
    def w(*a, **k):
        if not session.get("uid"): return redirect(url_for("login"))
        return fn(*a, **k)
    return w

def roles(*allowed):
    def deco(fn):
        @wraps(fn)
        def w(*a, **k):
            if not session.get("uid"): return redirect(url_for("login"))
            if session.get("role") not in allowed: abort(403)
            return fn(*a, **k)
        return w
    return deco

def same_school_or_admin():
    return session.get("role") == "admin" or session.get("school_id") is not None

LOGIN = """
<!doctype html><html lang=de><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Schulportal – Login</title><style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:linear-gradient(135deg,#08152d,#102c54,#174477);font-family:Arial;color:#edf5ff}
.card{width:min(430px,92vw);background:#122746;border:1px solid #29486f;border-radius:22px;padding:32px;box-shadow:0 25px 70px #0006}
.logo{color:#9ecbff;letter-spacing:2px;font-weight:bold;font-size:13px}h1{margin:12px 0 5px}.muted{color:#a9bdd7;line-height:1.5}
label{display:block;margin:17px 0 7px;font-size:13px}input{width:100%;padding:13px;border:1px solid #35577f;border-radius:9px;background:#0b1c35;color:white}
button{width:100%;padding:13px;margin-top:20px;background:#3185df;border:0;border-radius:9px;color:white;font-weight:bold;cursor:pointer}
.note{background:#0c203a;padding:12px;border-radius:9px;color:#b8cce5;font-size:12px;line-height:1.7;margin-top:17px}.err{background:#542d3a;padding:10px;border-radius:8px;margin-top:12px}
.checkrow{display:block;padding:7px 10px;margin:4px 0;background:#193557;border-radius:8px}.checkrow input{width:auto;margin-right:8px}\n</style><main class=card><div class=logo>🎓 SCHULPORTAL 2.4</div><h1>Anmelden</h1><p class=muted>Dein Zugang zur Schulplattform.</p>
{% for m in get_flashed_messages() %}<div class=err>{{m}}</div>{% endfor %}
<form method=post><input type=hidden name=_csrf value="{{csrf()}}"><label>Benutzername</label><input name=username required autocomplete=username><label>Passwort</label><input name=password type=password required autocomplete=current-password><button>Anmelden →</button></form>
<div class=note><b>Demo-Zugänge</b><br>Administrator: admin / Admin123!<br>Lehrer: lehrer / Lehrer123!<br>Schüler: schueler / Schueler123!<br><br>Bei einer vorhandenen Datenbank bleiben die bisherigen Konten und Einträge erhalten.</div></main>
"""

STYLE = """
<style>
:root{--bg:#09172b;--panel:#122744;--panel2:#193557;--line:#294766;--blue:#3185df;--txt:#edf4ff;--muted:#a9bdd7}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font-family:Arial}
header{background:#102644;border-bottom:1px solid var(--line);padding:16px 24px;display:flex;justify-content:space-between;gap:12px}
.brand{font-weight:bold;letter-spacing:1.4px;color:#a9d1ff}.who{color:var(--muted);font-size:13px}
.layout{display:grid;grid-template-columns:235px 1fr;min-height:calc(100vh - 58px)}aside{background:#0d203a;padding:18px 13px;border-right:1px solid var(--line)}
nav a{display:block;padding:11px 12px;margin:4px 0;border-radius:8px;color:#c7d9ee;text-decoration:none;font-size:14px}nav a:hover{background:#1b3d65;color:white}
main{padding:26px;max-width:1350px;width:100%}.eyebrow{font-size:11px;color:#83baff;letter-spacing:1.5px;text-transform:uppercase;font-weight:bold}
h1{margin:7px 0;font-size:27px}.sub,.muted{color:var(--muted)}.sub{margin:0 0 22px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:13px;padding:18px;margin-bottom:15px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px}.stat{font-size:27px;font-weight:bold;margin:9px 0}
h2{font-size:17px;margin:0 0 13px}label{display:block;color:#c5d9ef;font-size:12px;margin:10px 0 6px}
input,select,textarea{width:100%;padding:10px;border:1px solid #35577f;border-radius:8px;background:#0b1c35;color:white;font:inherit}
textarea{min-height:75px}h2{margin-top:22px}h3{margin-top:0}.checkcell{display:flex;align-items:center;gap:8px;margin:0}.checkcell input{width:auto;accent-color:#3185df}.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:10px}
button,.btn{display:inline-block;background:var(--blue);border:0;color:white;border-radius:8px;padding:10px 14px;font-weight:bold;cursor:pointer;text-decoration:none;margin-top:12px}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:10px 8px;border-bottom:1px solid var(--line)}th{color:#9fc6f2}.tablewrap{overflow-x:auto}
.flash{background:#214b3b;border:1px solid #34775b;padding:10px;border-radius:8px;margin-bottom:14px}
.pill{display:inline-block;border-radius:20px;padding:4px 9px;background:#254b70;color:#cfe5ff;font-size:11px}
.timetable-grid{min-width:850px}.timetable-grid th,.timetable-grid td{vertical-align:top;padding:8px}.timetable-grid thead th{background:#193557}.period-head{min-width:100px}.empty-period{color:#637d9c;text-align:center}.lesson-card{background:#193b60;border:1px solid #315d87;border-left:4px solid #3185df;border-radius:9px;padding:10px;min-height:105px;display:flex;flex-direction:column;gap:6px}.lesson-card span{font-size:12px;color:#c2d7ef}.lesson-open,.small-link{font-size:12px;color:#8fc5ff;text-decoration:none;font-weight:bold}.lesson-open:hover,.small-link:hover{text-decoration:underline}.timetable-wrap{border-radius:8px}@media(max-width:760px){.layout{grid-template-columns:1fr}aside{border-right:0;border-bottom:1px solid var(--line)}nav{display:flex;overflow:auto}nav a{white-space:nowrap}main{padding:16px}}
</style>
"""

def shell(title, subtitle, body, active=""):
    u = current_user()
    if u["role"] == "admin":
        links = [("Übersicht","/"),("Schulen verwalten","/admin/schools"),("Benutzer verwalten","/admin/users"),("Klassen & Fächer","/admin/structure")]
    elif u["role"] == "parent":
        links = [("Elternbereich","/eltern"),("Passwort ändern","/account/password")]
    else:
        links = [("Übersicht","/"),("Stundenplan","/timetable"),("Vertretungsplan","/substitutions"),("Schulkalender","/calendar"),("Notenbuch","/grades"),("Anwesenheit","/attendance"),("Hausaufgaben","/homework"),("Unterrichtsmittel","/materials"),("Tests & Arbeiten","/assessments"),("Klassenbuch","/lessons"),("Mitteilungen","/messages")]
    nav = "".join(f'<a href="{href}">{label}</a>' for label,href in links)
    flashes = "".join(f'<div class=flash>{m}</div>' for m in []) 
    return render_template_string(f"""<!doctype html><html lang=de><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>{title} – Schulportal</title>{STYLE}
    <header><div class=brand>🎓 SCHULPORTAL 2.4</div><div class=who>{u['display_name']} · {u['role']} · <form method="post" action="/logout" style="display:inline"><input type="hidden" name="_csrf" value="{csrf()}"><button style="margin:0;padding:4px 8px;background:transparent;color:#9fc6f2">Abmelden</button></form></div></header>
    <div class=layout><aside><nav>{nav}</nav></aside><main><div class=eyebrow>{u['role']}</div><h1>{title}</h1><p class=sub>{subtitle}</p>{''.join(f'<div class=flash>{m}</div>' for m in get_flashed_messages())}{body}</main></div></html>""")

def school_students(sid):
    return db().execute("SELECT id,display_name,class_name FROM users WHERE role='student' AND school_id=? ORDER BY display_name",(sid,)).fetchall()

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method=="POST":
        u=db().execute("SELECT * FROM users WHERE username=?",(request.form.get("username","").strip(),)).fetchone()
        if u and check_password_hash(u["password_hash"],request.form.get("password","")):
            session.clear(); session["uid"]=u["id"]; session["role"]=u["role"]; session["school_id"]=u["school_id"]; session["_csrf"]=secrets.token_urlsafe(24)
            return redirect(url_for("change_password") if u["must_change_password"] else "/")
        flash("Benutzername oder Passwort stimmt nicht.")
    return render_template_string(LOGIN, csrf=csrf, get_flashed_messages=get_flashed_messages)

@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect("/login")



@app.route("/eltern")
@roles("parent")
def parent_dashboard():
    c=db(); u=current_user()
    children=c.execute("SELECT s.* FROM parent_links p JOIN users s ON s.id=p.student_id WHERE p.parent_id=? AND s.school_id=? ORDER BY s.display_name",(u["id"],u["school_id"])).fetchall()
    sections=[]
    for child in children:
        grades=c.execute("SELECT subject,AVG(grade) avg,COUNT(*) n FROM grades WHERE student_id=? AND school_id=? GROUP BY subject ORDER BY subject",(child["id"],u["school_id"])).fetchall()
        attendance=c.execute("SELECT COUNT(*) n FROM attendance WHERE student_id=? AND school_id=? AND status<>'Anwesend'",(child["id"],u["school_id"])).fetchone()["n"]
        rows=''.join('<tr><td>'+html.escape(g["subject"])+'</td><td>'+format(float(g["avg"]),'.2f')+'</td><td>'+str(g["n"])+'</td></tr>' for g in grades)
        sections.append('<div class=card><h2>'+html.escape(child["display_name"])+' · Klasse '+html.escape(child["class_name"] or "–")+'</h2><h3>Notenübersicht</h3><div class=tablewrap><table><tr><th>Fach</th><th>Durchschnitt</th><th>Anzahl</th></tr>'+ (rows or '<tr><td colspan=3>Noch keine Noten.</td></tr>') +'</table></div><p>Erfasste Fehlzeiten: <b>'+str(attendance)+'</b></p></div>')
    return shell("Elternbereich","Nur lesbare Informationen zu den verknüpften Kindern.",''.join(sections) or '<div class=card>Noch keine Kinder zugeordnet. Bitte die Schulverwaltung kontaktieren.</div>')

@app.route("/account/password", methods=["GET","POST"])
@login_required
def change_password():
    c=db(); u=current_user()
    if request.method=="POST":
        old=request.form.get("old_password",""); new=request.form.get("new_password",""); confirm=request.form.get("confirm_password","")
        if not check_password_hash(u["password_hash"],old):
            flash("Das bisherige Passwort stimmt nicht.")
        elif len(new)<10 or new!=confirm:
            flash("Neues Passwort: mindestens 10 Zeichen; Eingaben müssen übereinstimmen.")
        else:
            c.execute("UPDATE users SET password_hash=?,must_change_password=0 WHERE id=?",(generate_password_hash(new),u["id"]))
            c.commit(); flash("Passwort erfolgreich geändert."); return redirect("/")
    body = """<div class=card><h2>Eigenes Passwort ändern</h2><form method=post>
    <input type=hidden name=_csrf value="{{ csrf() }}">
    <label>Bisheriges Passwort</label><input type=password name=old_password required>
    <label>Neues Passwort</label><input type=password name=new_password minlength=10 required>
    <label>Neues Passwort wiederholen</label><input type=password name=confirm_password minlength=10 required>
    <button>Passwort speichern</button></form></div>"""
    return shell("Passwort ändern","Ändere hier dein persönliches Zugangspasswort.",body)

@app.route("/")
@login_required
def home():
    u=current_user()
    if u["role"]=="parent":
        return redirect(url_for("parent_dashboard"))
    if u["role"]=="admin":
        c=db()
        schools=c.execute("SELECT COUNT(*) n FROM schools").fetchone()["n"]
        users=c.execute("SELECT COUNT(*) n FROM users WHERE role<>'admin'").fetchone()["n"]
        body=f"""<div class=grid><div class=card><div class=muted>Registrierte Schulen</div><div class=stat>{schools}</div></div><div class=card><div class=muted>Lehrer & Schüler</div><div class=stat>{users}</div></div></div>
        <div class=card><h2>Plattformverwaltung</h2><p>Hier kannst du Schulen anlegen, Konten erstellen und Klassen sowie Fächer verwalten.</p><a class=btn href=/admin/schools>Schulen verwalten</a> <a class=btn href=/admin/users>Benutzer anlegen</a></div>"""
        return shell("Administrator-Dashboard","Zentrale Verwaltung aller Schulen.",body)
    c=db(); sid=u["school_id"]
    if u["role"]=="teacher":
        n=c.execute("SELECT COUNT(*) n FROM users WHERE role='student' AND school_id=?",(sid,)).fetchone()["n"]
        body=f"""<div class=grid><div class=card><div class=muted>Schüler an deiner Schule</div><div class=stat>{n}</div></div><div class=card><div class=muted>Heute</div><div class=stat>{date.today().strftime('%d.%m.%Y')}</div></div></div>
        <div class=card><h2>Schnellzugriff</h2><a class=btn href=/grades>Noten eintragen</a> <a class=btn href=/attendance>Anwesenheit erfassen</a> <a class=btn href=/assessments>Test planen</a> <a class=btn href=/homework>Hausaufgaben</a> <a class=btn href=/materials>Unterrichtsmittel</a></div>"""
    else:
        rows=c.execute("SELECT grade,weight FROM grades WHERE student_id=?",(u["id"],)).fetchall()
        avg=sum(r["grade"]*r["weight"] for r in rows)/sum(r["weight"] for r in rows) if rows and sum(r["weight"] for r in rows)>0 else None
        tests=c.execute("SELECT * FROM assessments WHERE school_id=? AND class_name=? AND announced=1 AND assessment_date>=? ORDER BY assessment_date LIMIT 5",(sid,u["class_name"] or "",date.today().isoformat())).fetchall()
        test_html="".join(f"<tr><td>{t['assessment_date']}</td><td>{t['subject']}</td><td>{t['title']}</td></tr>" for t in tests)
        body=f"""<div class=grid><div class=card><div class=muted>Notendurchschnitt</div><div class=stat>{f'{avg:.2f}' if avg is not None else '–'}</div><div class=muted>Gewichteter Durchschnitt</div></div><div class=card><div class=muted>Klasse</div><div class=stat>{u['class_name'] or '–'}</div></div></div>
        <div class=card><h2>Nächste angekündigte Tests</h2><table><tr><th>Datum</th><th>Fach</th><th>Titel</th></tr>{test_html or '<tr><td colspan=3>Keine Termine</td></tr>'}</table></div>"""
    return shell("Übersicht","Dein Schulalltag auf einen Blick.",body)

@app.route("/admin/schools",methods=["GET","POST"])
@roles("admin")
def admin_schools():
    c=db()
    if request.method=="POST":
        name=request.form.get("name","").strip(); city=request.form.get("city","").strip()
        if name:
            c.execute("INSERT INTO schools(name,city,created_at) VALUES(?,?,?)",(name,city,date.today().isoformat())); c.commit(); flash("Schule wurde angelegt.")
        return redirect("/admin/schools")
    rows=c.execute("SELECT s.*,COUNT(u.id) users FROM schools s LEFT JOIN users u ON u.school_id=s.id GROUP BY s.id ORDER BY s.id").fetchall()
    table="".join(f"<tr><td>{html.escape(r['name'])}</td><td>{html.escape(r['city'] or '')}</td><td>{r['users']}</td></tr>" for r in rows)
    body=f"""<div class=card><h2>Neue Schule registrieren</h2><form method=post><input type=hidden name=_csrf value="{csrf()}"><div class=row><div><label>Schulname</label><input name=name required></div><div><label>Ort</label><input name=city></div></div><button>Schule erstellen</button></form></div>
    <div class=card><h2>Alle Schulen</h2><div class=tablewrap><table><tr><th>Name</th><th>Ort</th><th>Konten</th></tr>{table}</table></div></div>"""
    return shell("Schulen verwalten","Jede Schule erhält eine eigene Datenzuordnung.",body)


@app.route("/admin/users", methods=["GET","POST"])
@roles("admin")
def admin_users():
    c=db()
    if request.method=="POST":
        action=request.form.get("action","create"); uid=request.form.get("user_id",type=int)
        if action=="create":
            username=request.form.get("username","").strip(); password=request.form.get("password","")
            role=request.form.get("role",""); name=request.form.get("display_name","").strip()
            sid=request.form.get("school_id",type=int); cls=request.form.get("class_name","").strip() or None
            child_ids=request.form.getlist("student_ids")
            if not username or len(password)<10 or role not in ("teacher","student","parent") or not name or not c.execute("SELECT 1 FROM schools WHERE id=?",(sid,)).fetchone():
                flash("Ungültige Angaben. Startpasswort mindestens 10 Zeichen.")
            else:
                try:
                    cur=c.execute("INSERT INTO users(username,password_hash,role,display_name,class_name,school_id,must_change_password) VALUES(?,?,?,?,?,?,1)",
                                  (username,generate_password_hash(password),role,name,cls if role=="student" else None,sid))
                    new_id=cur.lastrowid
                    if cls and role=="student": c.execute("INSERT OR IGNORE INTO school_classes(school_id,name) VALUES(?,?)",(sid,cls))
                    if role=="parent":
                        for x in child_ids:
                            child_id=int(x)
                            if c.execute("SELECT 1 FROM users WHERE id=? AND role='student' AND school_id=?",(child_id,sid)).fetchone():
                                c.execute("INSERT OR IGNORE INTO parent_links(parent_id,student_id) VALUES(?,?)",(new_id,child_id))
                    c.commit(); flash("Konto erstellt. Beim ersten Login muss ein eigenes Passwort gesetzt werden.")
                except (sqlite3.IntegrityError,ValueError): flash("Benutzername bereits vergeben oder ungültige Schülerauswahl.")
            return redirect("/admin/users")
        if action=="assign_children":
            parent=c.execute("SELECT id,school_id,role FROM users WHERE id=?",(uid,)).fetchone()
            if not parent or parent["role"]!="parent":
                flash("Bitte zuerst ein gültiges Elternkonto auswählen.")
            else:
                selected={int(x) for x in request.form.getlist("child_ids") if x.isdigit()}
                valid={r["id"] for r in c.execute(
                    "SELECT id FROM users WHERE role='student' AND school_id=?",
                    (parent["school_id"],)).fetchall()}
                c.execute("DELETE FROM parent_links WHERE parent_id=?",(uid,))
                for child_id in selected & valid:
                    c.execute("INSERT OR IGNORE INTO parent_links(parent_id,student_id) VALUES(?,?)",(uid,child_id))
                c.commit()
                flash(f"Zuordnung gespeichert: {len(selected & valid)} Schüler/in(nen) diesem Elternkonto zugewiesen.")
            return redirect("/admin/users")
        target=c.execute("SELECT * FROM users WHERE id=? AND role<>'admin'",(uid,)).fetchone()
        if target and action=="update":
            username=request.form.get("username","").strip(); name=request.form.get("display_name","").strip()
            role=request.form.get("role",""); sid=request.form.get("school_id",type=int)
            cls=request.form.get("class_name","").strip() or None; child_ids=request.form.getlist("student_ids")
            try:
                if not username or not name or role not in ("teacher","student","parent") or not c.execute("SELECT 1 FROM schools WHERE id=?",(sid,)).fetchone():
                    flash("Ungültige Kontodaten.")
                else:
                    c.execute("UPDATE users SET username=?,display_name=?,role=?,school_id=?,class_name=? WHERE id=?",
                              (username,name,role,sid,cls if role=="student" else None,uid))
                    c.execute("DELETE FROM parent_links WHERE parent_id=?",(uid,))
                    if role=="parent":
                        for x in child_ids:
                            child_id=int(x)
                            if c.execute("SELECT 1 FROM users WHERE id=? AND role='student' AND school_id=?",(child_id,sid)).fetchone():
                                c.execute("INSERT OR IGNORE INTO parent_links(parent_id,student_id) VALUES(?,?)",(uid,child_id))
                    c.commit(); flash("Benutzerdaten gespeichert.")
            except (sqlite3.IntegrityError,ValueError): flash("Benutzername bereits vergeben oder ungültige Schülerauswahl.")
        elif target and action=="reset":
            temporary=secrets.token_urlsafe(9)
            c.execute("UPDATE users SET password_hash=?,must_change_password=1 WHERE id=?",(generate_password_hash(temporary),uid))
            c.commit(); flash("Temporäres Passwort (nur jetzt sichtbar): "+temporary)
        elif target and action=="force":
            c.execute("UPDATE users SET must_change_password=1 WHERE id=?",(uid,))
            c.commit(); flash("Passwortwechsel beim nächsten Login erzwungen.")
        elif target and action=="delete":
            c.execute("DELETE FROM users WHERE id=?",(uid,)); c.commit(); flash("Benutzerkonto gelöscht.")
        return redirect("/admin/users")

    schools=c.execute("SELECT * FROM schools ORDER BY name").fetchall()
    students=c.execute("SELECT id,display_name,class_name,school_id FROM users WHERE role='student' ORDER BY display_name").fetchall()
    rows=c.execute("SELECT u.*,s.name school FROM users u LEFT JOIN schools s ON s.id=u.school_id WHERE u.role<>'admin' ORDER BY s.name,u.role,u.display_name").fetchall()
    school_opts=''.join(f'<option value="{s["id"]}">{html.escape(s["name"])}</option>' for s in schools)
    rendered=[]
    for r in rows:
        opts=''.join(f'<option value="{s["id"]}" {"selected" if s["id"]==r["school_id"] else ""}>{html.escape(s["name"])}</option>' for s in schools)
        role_opts=''.join(f'<option value="{v}" {"selected" if v==r["role"] else ""}>{label}</option>' for v,label in (("teacher","Lehrkraft"),("student","Schüler/in"),("parent","Elternteil")))
        linked={x["student_id"] for x in c.execute("SELECT student_id FROM parent_links WHERE parent_id=?",(r["id"],)).fetchall()}
        child_opts=''.join(f'<option value="{s["id"]}" {"selected" if s["id"] in linked else ""}>{html.escape(s["display_name"])} · {html.escape(s["class_name"] or "ohne Klasse")}</option>' for s in students if s["school_id"]==r["school_id"])
        rendered.append(f'''<tr><td>{html.escape(r["display_name"])}</td><td>{html.escape(r["username"])}</td><td>{html.escape(r["role"])}</td><td>{html.escape(r["school"] or "–")}</td><td>{html.escape(r["class_name"] or "–")}</td><td>
        <details><summary>Bearbeiten</summary><form method=post><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=update><input type=hidden name=user_id value="{r["id"]}">
        <label>Name</label><input name=display_name value="{html.escape(r["display_name"],quote=True)}" required>
        <label>Benutzername</label><input name=username value="{html.escape(r["username"],quote=True)}" required>
        <label>Rolle</label><select name=role>{role_opts}</select><label>Schule</label><select name=school_id>{opts}</select>
        <label>Klasse (Schüler/in)</label><input name=class_name value="{html.escape(r["class_name"] or "",quote=True)}">
        <label>Verknüpfte Kinder (Mehrfachauswahl mit Strg)</label><select name=student_ids multiple size=4>{child_opts}</select><button>Speichern</button></form></details>
        <form method=post><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=reset><input type=hidden name=user_id value="{r["id"]}"><button>Passwort zurücksetzen</button></form>
        <form method=post><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=force><input type=hidden name=user_id value="{r["id"]}"><button>Passwortwechsel erzwingen</button></form>
        <form method=post onsubmit="return confirm('Dieses Konto wirklich löschen?');"><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=delete><input type=hidden name=user_id value="{r["id"]}"><button style="background:#a83d50">Konto löschen</button></form></td></tr>''')
    child_options=''.join(f'<option value="{s["id"]}">{html.escape(s["display_name"])} · {html.escape(s["class_name"] or "ohne Klasse")}</option>' for s in students)
    body=f'''<div class=card><h2>Benutzerkonto anlegen</h2><form method=post><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=create><div class=row>
    <div><label>Name</label><input name=display_name required></div><div><label>Benutzername</label><input name=username required></div>
    <div><label>Startpasswort (mind. 10 Zeichen)</label><input name=password type=password minlength=10 required></div>
    <div><label>Rolle</label><select name=role><option value=teacher>Lehrkraft</option><option value=student>Schüler/in</option><option value=parent>Elternteil</option></select></div>
    <div><label>Schule</label><select name=school_id required>{school_opts}</select></div><div><label>Klasse (Schüler/in)</label><input name=class_name></div>
    <div><label>Verknüpfte Kinder (Elternkonto)</label><select name=student_ids multiple size=4>{child_options}</select></div></div><button>Konto erstellen</button></form>
    <p class=muted>Ein Elternkonto kann mehrere Schülerkonten derselben Schule einsehen.</p></div>
    <div class=card><h2>Benutzerkonten verwalten</h2><div class=tablewrap><table><tr><th>Name</th><th>Login</th><th>Rolle</th><th>Schule</th><th>Klasse</th><th>Aktionen</th></tr>{''.join(rendered) or '<tr><td colspan=6>Keine Konten vorhanden.</td></tr>'}</table></div></div>'''
    parent_rows=c.execute("SELECT id,display_name,school_id FROM users WHERE role='parent' ORDER BY display_name").fetchall()
    assignment_panels=[]
    for parent in parent_rows:
        chosen={x["student_id"] for x in c.execute(
            "SELECT student_id FROM parent_links WHERE parent_id=?",(parent["id"],)).fetchall()}
        children=c.execute("SELECT id,display_name,class_name FROM users WHERE role='student' AND school_id=? ORDER BY class_name,display_name",
                           (parent["school_id"],)).fetchall()
        checks=''.join(
            f'<label class="checkrow"><input type="checkbox" name="child_ids" value="{ch["id"]}" {"checked" if ch["id"] in chosen else ""}> {html.escape(ch["display_name"])} · Klasse {html.escape(ch["class_name"] or "–")}</label>'
            for ch in children
        )
        assignment_panels.append(
            f'<div class=card><h3>{html.escape(parent["display_name"])}</h3>'
            f'<form method=post><input type=hidden name=_csrf value="{csrf()}">'
            f'<input type=hidden name=action value=assign_children><input type=hidden name=user_id value="{parent["id"]}">'
            f'<p>Schülerkonten dieser Schule auswählen:</p>{checks or "<p>In dieser Schule gibt es noch keine Schülerkonten.</p>"}'
            f'<button>Eltern-Schüler-Zuordnung speichern</button></form></div>'
        )
    body += '<h2>Elternkonten mit Schülerkonten verknüpfen</h2>' + (
        ''.join(assignment_panels) or '<div class=card>Lege zuerst ein Benutzerkonto mit der Rolle Elternteil an.</div>'
    )
    return shell("Benutzer verwalten","Konten anlegen, bearbeiten, zurücksetzen und löschen.",body)

@app.route("/admin/structure",methods=["GET","POST"])
@roles("admin")
def admin_structure():
    c=db()
    if request.method=="POST":
        action=request.form.get("action","create")
        sid=request.form.get("school_id",type=int)
        kind=request.form.get("kind")
        name=request.form.get("name","").strip()
        item_id=request.form.get("item_id",type=int)
        if action=="create":
            if sid and name and kind in ("class","subject"):
                if kind=="class": c.execute("INSERT OR IGNORE INTO school_classes(school_id,name) VALUES(?,?)",(sid,name))
                else: c.execute("INSERT OR IGNORE INTO subjects(school_id,name) VALUES(?,?)",(sid,name))
                c.commit(); flash("Eintrag gespeichert.")
            else: flash("Bitte Schule, Typ und Namen angeben.")
        elif action=="update":
            if not sid or not item_id or not name or kind not in ("class","subject"): abort(400)
            if kind=="class":
                old=c.execute("SELECT name FROM school_classes WHERE id=? AND school_id=?",(item_id,sid)).fetchone()
                if not old: abort(404)
                if c.execute("SELECT 1 FROM school_classes WHERE school_id=? AND name=? AND id<>?",(sid,name,item_id)).fetchone():
                    flash("Diese Klasse existiert bereits.")
                else:
                    old_name=old["name"]
                    for table in ("users","timetable_entries","homework_tasks","material_items","assessments","lessons","school_events"):
                        c.execute(f"UPDATE {table} SET class_name=? WHERE school_id=? AND class_name=?",(name,sid,old_name))
                    c.execute("UPDATE school_classes SET name=? WHERE id=? AND school_id=?",(name,item_id,sid))
                    c.commit(); flash("Klasse und zugehörige Einträge wurden aktualisiert.")
            else:
                old=c.execute("SELECT name FROM subjects WHERE id=? AND school_id=?",(item_id,sid)).fetchone()
                if not old: abort(404)
                if c.execute("SELECT 1 FROM subjects WHERE school_id=? AND name=? AND id<>?",(sid,name,item_id)).fetchone():
                    flash("Dieses Fach existiert bereits.")
                else:
                    old_name=old["name"]
                    for table in ("grades","assessments","lessons","homework_tasks","material_items","timetable_entries"):
                        c.execute(f"UPDATE {table} SET subject=? WHERE school_id=? AND subject=?",(name,sid,old_name))
                    c.execute("UPDATE subject_rules SET subject=? WHERE school_id=? AND subject=?",(name,sid,old_name))
                    c.execute("UPDATE subjects SET name=? WHERE id=? AND school_id=?",(name,item_id,sid))
                    c.commit(); flash("Fach und zugehörige Einträge wurden aktualisiert.")
        elif action=="delete":
            if not sid or not item_id or kind not in ("class","subject"): abort(400)
            if kind=="class":
                row=c.execute("SELECT name FROM school_classes WHERE id=? AND school_id=?",(item_id,sid)).fetchone()
                if not row: abort(404)
                cls=row["name"]
                # Klasse entfernen, aber Benutzerkonten sowie persönliche Noten/Anwesenheit behalten.
                student_ids=[x["id"] for x in c.execute("SELECT id FROM users WHERE school_id=? AND class_name=?",(sid,cls)).fetchall()]
                for table in ("timetable_entries", "homework_tasks", "material_items", "assessments", "lessons", "school_events"):
                    c.execute(f"DELETE FROM {table} WHERE school_id=? AND class_name=?",(sid,cls))
                for student_id in student_ids:
                    c.execute("UPDATE users SET class_name=NULL WHERE id=? AND school_id=?",(student_id,sid))
                c.execute("DELETE FROM school_classes WHERE id=? AND school_id=?",(item_id,sid))
                c.commit(); flash("Klasse gelöscht. Schülerkonten bleiben erhalten und sind jetzt keiner Klasse zugeordnet; klassenbezogene Stunden und Termine wurden entfernt.")
            else:
                row=c.execute("SELECT name FROM subjects WHERE id=? AND school_id=?",(item_id,sid)).fetchone()
                if not row: abort(404)
                sub=row["name"]
                used=any(c.execute(f"SELECT 1 FROM {table} WHERE school_id=? AND subject=? LIMIT 1",(sid,sub)).fetchone()
                         for table in ("grades","assessments","lessons","homework_tasks","material_items","timetable_entries"))
                if used: flash("Das Fach wird noch verwendet und kann deshalb nicht gelöscht werden.")
                else:
                    c.execute("DELETE FROM subject_rules WHERE school_id=? AND subject=?",(sid,sub))
                    c.execute("DELETE FROM subjects WHERE id=? AND school_id=?",(item_id,sid)); c.commit(); flash("Fach gelöscht.")
        return redirect("/admin/structure")
    schools=c.execute("SELECT * FROM schools ORDER BY name").fetchall()
    opts="".join(f"<option value={s['id']}>{s['name']}</option>" for s in schools)
    classes=c.execute("SELECT sc.id,sc.school_id,sc.name,s.name school FROM school_classes sc JOIN schools s ON s.id=sc.school_id ORDER BY s.name,sc.name").fetchall()
    subjects=c.execute("SELECT sb.id,sb.school_id,sb.name,s.name school FROM subjects sb JOIN schools s ON s.id=sb.school_id ORDER BY s.name,sb.name").fetchall()
    cl="".join(
        f'''<tr><td>{html.escape(r["school"])}</td><td>{html.escape(r["name"])}</td><td>
        <details><summary>Bearbeiten</summary><form method=post><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=update><input type=hidden name=kind value=class><input type=hidden name=school_id value="{r["school_id"]}"><input type=hidden name=item_id value="{r["id"]}"><input name=name value="{html.escape(r["name"],quote=True)}" required><button>Speichern</button></form></details>
        <form method=post onsubmit="return confirm('Klasse wirklich löschen?');"><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=delete><input type=hidden name=kind value=class><input type=hidden name=school_id value="{r["school_id"]}"><input type=hidden name=item_id value="{r["id"]}"><button style="background:#a83d50">Löschen</button></form></td></tr>'''
        for r in classes)
    su="".join(
        f'''<tr><td>{html.escape(r["school"])}</td><td>{html.escape(r["name"])}</td><td>
        <details><summary>Bearbeiten</summary><form method=post><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=update><input type=hidden name=kind value=subject><input type=hidden name=school_id value="{r["school_id"]}"><input type=hidden name=item_id value="{r["id"]}"><input name=name value="{html.escape(r["name"],quote=True)}" required><button>Speichern</button></form></details>
        <form method=post onsubmit="return confirm('Fach wirklich löschen?');"><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=delete><input type=hidden name=kind value=subject><input type=hidden name=school_id value="{r["school_id"]}"><input type=hidden name=item_id value="{r["id"]}"><button style="background:#a83d50">Löschen</button></form></td></tr>'''
        for r in subjects)
    body=f"""<div class=card><h2>Klasse oder Fach hinzufügen</h2><form method=post><input type=hidden name=_csrf value="{csrf()}"><div class=row><div><label>Schule</label><select name=school_id>{opts}</select></div><div><label>Typ</label><select name=kind><option value=class>Klasse</option><option value=subject>Fach</option></select></div><div><label>Name</label><input name=name required placeholder="z. B. 8a oder Mathematik"></div></div><button>Speichern</button></form></div>
    <div class=grid><div class=card><h2>Klassen</h2><table><tr><th>Schule</th><th>Klasse</th><th>Aktionen</th></tr>{cl or '<tr><td colspan=3>Keine</td></tr>'}</table></div><div class=card><h2>Fächer</h2><table><tr><th>Schule</th><th>Fach</th><th>Aktionen</th></tr>{su or '<tr><td colspan=3>Keine</td></tr>'}</table></div></div>"""
    return shell("Klassen & Fächer","Schulstruktur verwalten.",body)

@app.route("/grades",methods=["GET","POST"])
@roles("teacher","student")
def grades():
    c=db(); u=current_user(); sid=u["school_id"]
    classes=[r["name"] for r in c.execute(
        "SELECT name FROM school_classes WHERE school_id=? UNION SELECT DISTINCT class_name FROM users WHERE school_id=? AND class_name IS NOT NULL AND class_name<>'' ORDER BY name",(sid,sid)).fetchall()]
    subjects=[r["name"] for r in c.execute(
        "SELECT name FROM subjects WHERE school_id=? UNION SELECT DISTINCT subject FROM grades WHERE school_id=? ORDER BY name",(sid,sid)).fetchall()]
    selected_class=request.values.get("class_name","").strip()
    selected_subject=request.values.get("subject","").strip()
    sort=request.values.get("sort","last")
    if sort not in ("last","first"): sort="last"

    if request.method=="POST":
        if u["role"]!="teacher": abort(403)
        student_id=request.form.get("student_id",type=int)
        subject=request.form.get("subject","").strip()
        title=request.form.get("title","").strip()
        kind=request.form.get("kind","Sonstiges").strip()
        grade_text=request.form.get("grade"," ").replace(",",".").strip()
        try:
            val=float(grade_text); weight=float(request.form.get("weight","1").replace(",","."))
        except (TypeError,ValueError):
            val=0; weight=0
        stu=c.execute("SELECT id,class_name FROM users WHERE id=? AND role='student' AND school_id=?",(student_id,sid)).fetchone()
        if not stu or not subject or not title or kind not in ("Mündlich","Test","Klassenarbeit","Sonstiges") or not 1<=val<=6 or weight<=0:
            flash("Bitte Schüler, Fach, Art, Titel, gültige Note (1 bis 6) und Gewichtung größer 0 angeben.")
        else:
            c.execute("INSERT INTO grades(student_id,subject,title,grade,weight,created_at,school_id,kind) VALUES(?,?,?,?,?,?,?,?)",
                      (student_id,subject,title,val,weight,date.today().isoformat(),sid,kind))
            c.execute("INSERT OR IGNORE INTO subjects(school_id,name) VALUES(?,?)",(sid,subject))
            c.commit(); flash("Note wurde gespeichert.")
        return redirect(url_for("grades",class_name=stu["class_name"] if stu else selected_class,subject=subject))

    if u["role"]=="student":
        rows=c.execute("SELECT g.*,u.display_name,u.class_name FROM grades g JOIN users u ON u.id=g.student_id WHERE g.student_id=? AND g.school_id=? ORDER BY g.subject,g.created_at DESC,g.id DESC",(u["id"],sid)).fetchall()
    else:
        sql="SELECT g.*,u.display_name,u.class_name FROM grades g JOIN users u ON u.id=g.student_id WHERE g.school_id=?"
        args=[sid]
        if selected_class:
            sql+=" AND u.class_name=?"; args.append(selected_class)
        if selected_subject:
            sql+=" AND g.subject=?"; args.append(selected_subject)
        sql+=" ORDER BY u.class_name,u.display_name,g.subject,g.created_at DESC,g.id DESC"
        rows=c.execute(sql,args).fetchall()
        rows=sorted(rows,key=lambda r:(r["class_name"] or "",roster_sort_key(r["display_name"],sort),r["subject"],r["created_at"],r["id"]))

    def avg_for(items):
        denom=sum(float(x["weight"]) for x in items)
        return sum(float(x["grade"])*float(x["weight"]) for x in items)/denom if denom else None
    overall=avg_for(rows)
    form=""
    if u["role"]=="teacher":
        students=school_students(sid)
        if selected_class:
            students=[x for x in students if x["class_name"]==selected_class]
        student_opts="".join(f'<option value="{x["id"]}">{html.escape(x["display_name"])} ({html.escape(x["class_name"] or "ohne Klasse")})</option>' for x in students)
        class_opts="".join(f'<option value="{html.escape(cl)}" {"selected" if cl==selected_class else ""}>{html.escape(cl)}</option>' for cl in classes)
        subject_opts="".join(f'<option value="{html.escape(sub)}" {"selected" if sub==selected_subject else ""}>{html.escape(sub)}</option>' for sub in subjects)
        form=f'''<div class=card><h2>Neue Note eintragen</h2><form method=post><input type=hidden name=_csrf value="{csrf()}"><div class=row>
        <div><label>Schüler</label><select name=student_id required>{student_opts}</select></div>
        <div><label>Fach</label><input name=subject value="{html.escape(selected_subject)}" list=subjects-list required><datalist id=subjects-list>{''.join(f'<option value="{html.escape(x)}">' for x in subjects)}</datalist></div>
        <div><label>Notenart</label><select name=kind><option>Mündlich</option><option>Test</option><option>Klassenarbeit</option><option>Sonstiges</option></select></div>
        <div><label>Leistung / Titel</label><input name=title required placeholder="z. B. Klassenarbeit 1"></div>
        <div><label>Note (1–6)</label><input name=grade type=number min=1 max=6 step=.1 required></div>
        <div><label>Gewichtung</label><input name=weight type=number min=.1 step=.1 value=1 required></div></div>
        <p class=muted>Die Gewichtung bestimmt den Einfluss auf den Durchschnitt. Gewicht 2 zählt doppelt so stark wie Gewicht 1.</p><button>Note speichern</button></form></div>
        <div class=card><h2>Notenbuch filtern</h2><form method=get><div class=row>
        <div><label>Klasse</label><select name=class_name><option value="">Alle Klassen</option>{class_opts}</select></div>
        <div><label>Fach</label><select name=subject><option value="">Alle Fächer</option>{subject_opts}</select></div><div><label>Sortierung</label><select name=sort><option value=last {"selected" if sort=="last" else ""}>Nach Nachname</option><option value=first {"selected" if sort=="first" else ""}>Nach Vorname</option></select></div></div><button>Ansicht anzeigen</button> <a class=btn href=/grades>Filter zurücksetzen</a></form></div>'''

    # View A: compact overall table (student + subject average).
    groups={}
    for r in rows:
        key=(r["class_name"] or "–",r["display_name"],r["subject"])
        groups.setdefault(key,[]).append(r)
    overview_rows=[]
    for (cls,name,sub),items in groups.items():
        av=avg_for(items)
        overview_rows.append(f'<tr><td>{html.escape(cls)}</td><td>{html.escape(name)}</td><td>{html.escape(sub)}</td><td><b>{av:.2f}</b></td><td>{len(items)}</td></tr>')
    overview=''.join(overview_rows) or '<tr><td colspan=5>Noch keine Noten vorhanden.</td></tr>'

    # View B: one detailed table per subject.
    by_subject={}
    for r in rows: by_subject.setdefault(r["subject"],[]).append(r)
    subject_tables=[]
    for sub,items in by_subject.items():
        kind_order={"Klassenarbeit":0,"Test":1,"Mündlich":2,"Sonstiges":3}
        items=sorted(items,key=lambda r:(kind_order.get(r["kind"] or "Sonstiges",9),roster_sort_key(r["display_name"],sort),r["created_at"]))
        detail=''.join(f'<tr><td>{html.escape(r["class_name"] or "–")}</td><td>{html.escape(r["display_name"])}</td><td>{html.escape(r["title"])}</td><td>{html.escape(r["kind"] or "Sonstiges")}</td><td><b>{float(r["grade"]):g}</b></td><td>{float(r["weight"]):g}</td><td>{html.escape(r["created_at"])}</td>{("<td><a class=btn href=/grades/edit/"+str(r["id"])+">Bearbeiten</a></td>" if u["role"]=="teacher" else "")}</tr>' for r in items)
        av=avg_for(items)
        subject_tables.append(f'''<div class=card><h3>{html.escape(sub)} <span class=pill>Fach-Durchschnitt: {f'{av:.2f}' if av is not None else '–'}</span></h3><div class=tablewrap><table><tr><th>Klasse</th><th>Schüler</th><th>Leistung</th><th>Art</th><th>Note</th><th>Gewicht</th><th>Datum</th>{"<th>Aktion</th>" if u["role"]=="teacher" else ""}</tr>{detail}</table></div></div>''')
    details=''.join(subject_tables) or '<div class=card><p class=muted>Für diese Auswahl gibt es noch keine Fachnoten.</p></div>'
    body=form+f'''<div class=card><h2>Gesamtübersicht</h2><p class=muted>Gewichteter Durchschnitt der angezeigten Noten: <b>{f'{overall:.2f}' if overall is not None else '–'}</b></p>
    <div class=tablewrap><table><tr><th>Klasse</th><th>Schüler</th><th>Fach</th><th>Fach-Durchschnitt</th><th>Anzahl Noten</th></tr>{overview}</table></div></div>
    <h2>Einzelansichten nach Fach</h2>{details}'''

    matrix_groups={}
    for rr in rows:
        matrix_groups.setdefault((rr["class_name"] or "–",rr["display_name"],rr["subject"]),[]).append(rr)
    matrix_blocks=[]
    for (clsn,student_name,subj), records in matrix_groups.items():
        headers=''.join('<th>'+html.escape(x["title"])+'<br><small>'+html.escape(x["kind"] or "Sonstiges")+'</small></th>' for x in records)
        cells=''.join(('<td><a class=btn href="/grades/edit/'+str(x["id"])+'">'+format(float(x["grade"]),'.1f')+' ✎</a></td>' if u["role"]=="teacher" else '<td>'+format(float(x["grade"]),'.1f')+'</td>') for x in records)
        av=avg_for(records)
        matrix_blocks.append('<div class=card><h3>'+html.escape(student_name)+' · '+html.escape(subj)+' <span class=pill>Ø '+format(av,'.2f')+'</span></h3><div class=tablewrap><table><tr><th>Schüler/in</th>'+headers+'<th>Ø</th></tr><tr><td>'+html.escape(student_name)+'</td>'+cells+'<td><b>'+format(av,'.2f')+'</b></td></tr></table></div></div>')
    body += '<h2>Notenraster – Schüler und Leistungsnachweise</h2>' + (''.join(matrix_blocks) or '<div class=card>Noch keine Noten vorhanden.</div>')

    return shell("Notenbuch","Gesamtübersicht und einzelne Fach-Tabellen.",body)

@app.route("/attendance",methods=["GET","POST"])
@roles("teacher","student")
def attendance():
    c=db(); u=current_user(); sid=u["school_id"]
    reason_options=["Krankheit","Entschuldigt","Unentschuldigt","Verspätung","Sonstiges"]
    classes=[r["name"] for r in c.execute(
        "SELECT name FROM school_classes WHERE school_id=? UNION SELECT DISTINCT class_name FROM users WHERE school_id=? AND class_name IS NOT NULL AND class_name<>'' ORDER BY name",(sid,sid)).fetchall()]
    selected_class=request.values.get("class_name","").strip()
    lesson_date=request.values.get("lesson_date",date.today().isoformat())
    subject=request.values.get("subject","").strip()
    sort=request.values.get("sort","last")
    if sort not in ("last","first"): sort="last"

    if request.method=="POST":
        if u["role"]!="teacher": abort(403)
        selected_class=request.form.get("class_name","").strip()
        lesson_date=request.form.get("lesson_date","").strip()
        subject=request.form.get("subject","").strip()
        students=c.execute("SELECT id,display_name FROM users WHERE role='student' AND school_id=? AND class_name=?",(sid,selected_class)).fetchall()
        students=sorted(students,key=lambda x:roster_sort_key(x["display_name"],sort))
        if not selected_class or not lesson_date or not subject or not students:
            flash("Bitte Klasse, Datum und Fach auswählen. In dieser Klasse wurden keine Schüler gefunden.")
            return redirect("/attendance")
        errors=[]
        for st in students:
            present=request.form.get(f"present_{st['id']}")=="yes"
            category=request.form.get(f"reason_category_{st['id']}","").strip()
            note=request.form.get(f"reason_note_{st['id']}","").strip()
            if not present and (category not in reason_options or (category=="Sonstiges" and not note)):
                errors.append(st["display_name"])
        if errors:
            flash("Bitte bei jeder fehlenden Person eine passende Kategorie wählen und bei 'Sonstiges' zusätzlich eine Bemerkung eintragen: "+", ".join(errors))
            return redirect(url_for("attendance",class_name=selected_class,lesson_date=lesson_date,subject=subject))
        for st in students:
            present=request.form.get(f"present_{st['id']}")=="yes"
            category="" if present else request.form.get(f"reason_category_{st['id']}","").strip()
            note="" if present else request.form.get(f"reason_note_{st['id']}","").strip()
            status="Anwesend" if present else ("Verspätet" if category=="Verspätung" else "Fehlt")
            existing=c.execute("SELECT id FROM attendance WHERE student_id=? AND lesson_date=? AND subject=? AND school_id=? ORDER BY id DESC LIMIT 1",(st["id"],lesson_date,subject,sid)).fetchone()
            if existing:
                c.execute("UPDATE attendance SET status=?,note=?,reason_category=? WHERE id=?",(status,note,category,existing["id"]))
            else:
                c.execute("INSERT INTO attendance(student_id,lesson_date,subject,status,note,school_id,reason_category) VALUES(?,?,?,?,?,?,?)",(st["id"],lesson_date,subject,status,note,sid,category))
        c.commit(); flash("Die Anwesenheit der gesamten Klasse wurde gespeichert.")
        return redirect(url_for("attendance",class_name=selected_class,lesson_date=lesson_date,subject=subject))

    if u["role"]=="student":
        rows=c.execute("SELECT a.* FROM attendance a WHERE a.student_id=? AND a.school_id=? ORDER BY lesson_date DESC,id DESC",(u["id"],sid)).fetchall()
        table=''.join(f'<tr><td>{html.escape(r["lesson_date"])}</td><td>{html.escape(r["subject"])}</td><td>{html.escape(r["status"])}</td><td>{html.escape(r["reason_category"] or "–")}</td><td>{html.escape(r["note"] or "–")}</td></tr>' for r in rows)
        body=f'<div class=card><h2>Meine Anwesenheit</h2><div class=tablewrap><table><tr><th>Datum</th><th>Fach</th><th>Status</th><th>Grund</th><th>Bemerkung</th></tr>{table or "<tr><td colspan=5>Noch keine Einträge.</td></tr>"}</table></div></div>'
        return shell("Anwesenheit","Deine dokumentierten Anwesenheiten und Fehlzeiten.",body)

    class_opts=''.join(f'<option value="{html.escape(cl)}" {"selected" if cl==selected_class else ""}>{html.escape(cl)}</option>' for cl in classes)
    sort=request.args.get("sort", "last")
    if sort not in ("last", "first"): sort="last"
    students=[]
    if selected_class:
        students=c.execute("SELECT id,display_name FROM users WHERE role='student' AND school_id=? AND class_name=?",(sid,selected_class)).fetchall()
        students=sorted(students,key=lambda x:roster_sort_key(x["display_name"],sort))
    current={}
    if selected_class and subject:
        for st in students:
            rec=c.execute("SELECT status,note,reason_category FROM attendance WHERE student_id=? AND lesson_date=? AND subject=? AND school_id=? ORDER BY id DESC LIMIT 1",(st["id"],lesson_date,subject,sid)).fetchone()
            if rec: current[st["id"]]=rec
    roster=''
    for st in students:
        rec=current.get(st["id"])
        checked=(not rec or rec["status"] in ("Anwesend","Verspätet"))
        category=rec["reason_category"] if rec else ""
        note=rec["note"] if rec else ""
        options=''.join(f'<option value="{x}" {"selected" if x==category else ""}>{x}</option>' for x in reason_options)
        roster+=f'''<tr><td>{html.escape(st["display_name"])}</td><td><label class=checkcell><input type=checkbox name="present_{st['id']}" value=yes {'checked' if checked else ''}> Anwesend</label></td>
        <td><select name="reason_category_{st['id']}"><option value="">Grund auswählen</option>{options}</select></td><td><input name="reason_note_{st['id']}" placeholder="Zusätzliche Bemerkung (optional)" value="{html.escape(note or '',quote=True)}"></td></tr>'''
    class_form=f'''<div class=card><h2>Klasse und Unterrichtsstunde auswählen</h2><form method=get><div class=row>
    <div><label>Klasse</label><select name=class_name required><option value="">Bitte wählen</option>{class_opts}</select></div>
    <div><label>Datum</label><input type=date name=lesson_date value="{html.escape(lesson_date,quote=True)}" required></div>
    <div><label>Fach</label><input name=subject value="{html.escape(subject,quote=True)}" placeholder="z. B. Mathematik" required></div><div><label>Sortierung</label><select name=sort><option value=last {"selected" if sort=="last" else ""}>Nach Nachname</option><option value=first {"selected" if sort=="first" else ""}>Nach Vorname</option></select></div></div><button>Klassenliste laden</button></form></div>'''
    if selected_class and subject:
        roster_form=f'''<div class=card><h2>Anwesenheitsliste · {html.escape(selected_class)} · {html.escape(lesson_date)} · {html.escape(subject)}</h2>
        <p class=muted>Alle Schüler sind zunächst als anwesend markiert. Entferne das Häkchen bei fehlenden Schülern. Dann sind Kategorie und gegebenenfalls Bemerkung auszufüllen.</p>
        <form method=post><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=class_name value="{html.escape(selected_class,quote=True)}"><input type=hidden name=lesson_date value="{html.escape(lesson_date,quote=True)}"><input type=hidden name=subject value="{html.escape(subject,quote=True)}"><input type=hidden name=sort value="{sort}">
        <div class=tablewrap><table><tr><th>Schüler</th><th>Anwesenheit</th><th>Fehlgrund</th><th>Zusätzliche Bemerkung</th></tr>{roster or "<tr><td colspan=4>Keine Schüler in dieser Klasse angelegt.</td></tr>"}</table></div><button>Gesamte Klassenliste speichern</button></form></div>'''
    else:
        roster_form='<div class=card><p class=muted>Wähle zuerst Klasse, Datum und Fach aus, um die gemeinsame Anwesenheitsliste zu öffnen.</p></div>'
    return shell("Anwesenheit","Klassenliste mit Fehlgrund-Auswahl und zusätzlicher Bemerkung.",class_form+roster_form)

@app.route("/assessments",methods=["GET","POST"])
@roles("teacher","student")
def assessments():
    c=db(); u=current_user(); sid=u["school_id"]
    if request.method=="POST":
        if u["role"]!="teacher": abort(403)
        announced=1 if request.form.get("announced")=="yes" else 0
        c.execute("INSERT INTO assessments(class_name,subject,title,assessment_date,kind,announced,description,school_id) VALUES(?,?,?,?,?,?,?,?)",
                  (request.form.get("class_name",""),request.form.get("subject",""),request.form.get("title",""),request.form.get("assessment_date"),request.form.get("kind","Test"),announced,request.form.get("description",""),sid))
        c.commit(); flash("Prüfungstermin gespeichert."); return redirect("/assessments")
    if u["role"]=="student":
        rows=c.execute("SELECT * FROM assessments WHERE school_id=? AND class_name=? AND announced=1 ORDER BY assessment_date",(sid,u["class_name"] or "")).fetchall()
    else: rows=c.execute("SELECT * FROM assessments WHERE school_id=? ORDER BY assessment_date",(sid,)).fetchall()
    form=""
    if u["role"]=="teacher":
        form=f"""<div class=card><h2>Test oder Klassenarbeit planen</h2><form method=post><input type=hidden name=_csrf value="{csrf()}"><div class=row><div><label>Klasse</label><input name=class_name required></div><div><label>Fach</label><input name=subject required></div><div><label>Titel</label><input name=title required></div><div><label>Datum</label><input type=date name=assessment_date required></div><div><label>Art</label><select name=kind><option>Test</option><option>Klassenarbeit</option><option>Kurzkontrolle</option></select></div><div><label>Sichtbarkeit</label><select name=announced><option value=yes>Angekündigt</option><option value=no>Unangekündigt – nur Lehrer</option></select></div></div><label>Hinweise</label><textarea name=description></textarea><button>Termin speichern</button></form></div>"""
    t="".join(f"<tr><td>{r['assessment_date']}</td><td>{r['class_name']}</td><td>{r['subject']}</td><td>{r['title']}</td><td>{'Angekündigt' if r['announced'] else 'Nur Lehrer'}</td>{('<td><a class=btn href=/assessments/edit/'+str(r['id'])+'>Bearbeiten</a></td>' if u['role']=='teacher' else '')}</tr>" for r in rows)
    return shell("Tests & Arbeiten","Angekündigte Termine für Schüler, alle Termine für Lehrer.",form+f"<div class=card><table><tr><th>Datum</th><th>Klasse</th><th>Fach</th><th>Titel</th><th>Status</th></tr>{t or '<tr><td colspan=5>Keine Termine.</td></tr>'}</table></div>")

@app.route("/lessons",methods=["GET","POST"])
@roles("teacher","student")
def lessons():
    c=db(); u=current_user(); sid=u["school_id"]
    if request.method=="POST":
        if u["role"]!="teacher": abort(403)
        c.execute("INSERT INTO lessons(class_name,lesson_date,subject,topic,homework,school_id) VALUES(?,?,?,?,?,?)",(request.form.get("class_name",""),request.form.get("lesson_date"),request.form.get("subject",""),request.form.get("topic",""),request.form.get("homework",""),sid)); c.commit(); flash("Unterrichtseintrag gespeichert."); return redirect("/lessons")
    if u["role"]=="student": rows=c.execute("SELECT * FROM lessons WHERE school_id=? AND class_name=? ORDER BY lesson_date DESC",(sid,u["class_name"] or "")).fetchall()
    else: rows=c.execute("SELECT * FROM lessons WHERE school_id=? ORDER BY lesson_date DESC",(sid,)).fetchall()
    form=""
    if u["role"]=="teacher":
        form=f"""<div class=card><h2>Unterricht dokumentieren</h2><form method=post><input type=hidden name=_csrf value="{csrf()}"><div class=row><div><label>Klasse</label><input name=class_name required></div><div><label>Datum</label><input type=date name=lesson_date value="{date.today().isoformat()}"></div><div><label>Fach</label><input name=subject required></div><div><label>Thema</label><input name=topic required></div></div><label>Hausaufgaben</label><textarea name=homework></textarea><button>Speichern</button></form></div>"""
    t="".join(f"<tr><td>{r['lesson_date']}</td><td>{r['class_name']}</td><td>{r['subject']}</td><td>{r['topic']}</td><td>{r['homework']}</td></tr>" for r in rows)
    return shell("Klassenbuch","Unterrichtsinhalte und Hausaufgaben.",form+f"<div class=card><table><tr><th>Datum</th><th>Klasse</th><th>Fach</th><th>Thema</th><th>Hausaufgaben</th></tr>{t}</table></div>")

@app.route("/messages",methods=["GET","POST"])
@roles("teacher","student")
def messages():
    c=db(); u=current_user(); sid=u["school_id"]
    if request.method=="POST":
        if u["role"]!="teacher": abort(403)
        c.execute("INSERT INTO messages(class_name,title,body,created_at,school_id) VALUES(?,?,?,?,?)",(request.form.get("class_name",""),request.form.get("title",""),request.form.get("body",""),date.today().isoformat(),sid)); c.commit(); flash("Mitteilung veröffentlicht."); return redirect("/messages")
    if u["role"]=="student": rows=c.execute("SELECT * FROM messages WHERE school_id=? AND class_name IN (?, 'Alle') ORDER BY id DESC",(sid,u["class_name"] or "")).fetchall()
    else: rows=c.execute("SELECT * FROM messages WHERE school_id=? ORDER BY id DESC",(sid,)).fetchall()
    form=""
    if u["role"]=="teacher":
        form=f"""<div class=card><h2>Neue Mitteilung</h2><form method=post><input type=hidden name=_csrf value="{csrf()}"><div class=row><div><label>Klasse oder Alle</label><input name=class_name required></div><div><label>Titel</label><input name=title required></div></div><label>Nachricht</label><textarea name=body required></textarea><button>Veröffentlichen</button></form></div>"""
    t="".join(f"<div style='padding:12px 0;border-bottom:1px solid #294766'><div class=muted>{r['created_at']} · {r['class_name']}</div><b>{r['title']}</b><p>{r['body']}</p></div>" for r in rows)
    return shell("Mitteilungen","Nachrichten deiner Schule.",form+f"<div class=card>{t or 'Keine Mitteilungen.'}</div>")


def roster_sort_key(display_name, mode):
    parts=(display_name or "").strip().split()
    if mode == "last":
        return ((parts[-1] if parts else "").casefold(), (parts[0] if parts else "").casefold(), (display_name or "").casefold())
    return ((parts[0] if parts else "").casefold(), (parts[-1] if parts else "").casefold(), (display_name or "").casefold())

@app.route("/homework", methods=["GET", "POST"])
@roles("teacher", "student")
def homework():
    c=db(); u=current_user(); sid=u["school_id"]
    if request.method == "POST":
        if u["role"] != "teacher": abort(403)
        action=request.form.get("action", "create")
        if action == "create":
            cls=request.form.get("class_name", "").strip(); subject=request.form.get("subject", "").strip()
            title=request.form.get("title", "").strip(); due=request.form.get("due_date", "").strip()
            desc=request.form.get("description", "").strip()
            if not all((cls, subject, title, due)):
                flash("Bitte Klasse, Fach, Aufgabe und Abgabedatum ausfüllen.")
            else:
                c.execute("INSERT INTO homework_tasks(school_id,class_name,subject,title,due_date,description,created_at) VALUES(?,?,?,?,?,?,?)",
                          (sid,cls,subject,title,due,desc,date.today().isoformat()))
                c.commit(); flash("Hausaufgabe wurde angelegt.")
            return redirect("/homework")
        task_id=request.form.get("task_id", type=int)
        task=c.execute("SELECT * FROM homework_tasks WHERE id=? AND school_id=?",(task_id,sid)).fetchone()
        if not task: abort(404)
        students=c.execute("SELECT id FROM users WHERE role='student' AND school_id=? AND class_name=?",(sid,task["class_name"])).fetchall()
        allowed={x["id"] for x in students}
        for student_id in allowed:
            status=request.form.get(f"status_{student_id}", "Offen")
            if status not in ("Erledigt", "Nicht erledigt", "Entschuldigt", "Offen"): status="Offen"
            note=request.form.get(f"note_{student_id}", "").strip()
            c.execute("INSERT INTO homework_checks(task_id,student_id,status,note) VALUES(?,?,?,?) ON CONFLICT(task_id,student_id) DO UPDATE SET status=excluded.status,note=excluded.note",
                      (task_id,student_id,status,note))
        c.commit(); flash("Hausaufgabenkontrolle wurde gespeichert.")
        return redirect(url_for("homework", task_id=task_id, sort=request.form.get("sort", "last")))

    sort=request.args.get("sort", "last")
    if sort not in ("last", "first"): sort="last"
    selected=request.args.get("task_id", type=int)
    if u["role"] == "student":
        tasks=c.execute("SELECT * FROM homework_tasks WHERE school_id=? AND class_name=? ORDER BY due_date DESC,id DESC",(sid,u["class_name"] or "")).fetchall()
        out=[]
        for t in tasks:
            ck=c.execute("SELECT status,note FROM homework_checks WHERE task_id=? AND student_id=?",(t["id"],u["id"])).fetchone()
            out.append(f'<tr><td>{html.escape(t["due_date"])}</td><td>{html.escape(t["subject"])}</td><td>{html.escape(t["title"])}</td><td>{html.escape(t["description"] or "–")}</td><td>{html.escape(ck["status"] if ck else "Noch nicht kontrolliert")}</td></tr>')
        body='<div class=card><h2>Meine Hausaufgaben</h2><div class=tablewrap><table><tr><th>Abgabe</th><th>Fach</th><th>Aufgabe</th><th>Hinweise</th><th>Kontrolle</th></tr>'+(''.join(out) or '<tr><td colspan=5>Keine Hausaufgaben eingetragen.</td></tr>')+'</table></div></div>'
        return shell("Hausaufgaben", "Aufgaben und Rückmeldungen.", body)

    tasks=c.execute("SELECT * FROM homework_tasks WHERE school_id=? ORDER BY due_date DESC,id DESC",(sid,)).fetchall()
    task_opts=''.join(f'<option value="{t["id"]}" {"selected" if t["id"]==selected else ""}>{html.escape(t["class_name"])} · {html.escape(t["subject"])} · {html.escape(t["title"])} ({html.escape(t["due_date"])})</option>' for t in tasks)
    form=f'''<div class=card><h2>Neue Hausaufgabe</h2><form method=post><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=create><div class=row>
    <div><label>Klasse</label><input name=class_name required placeholder="z. B. 8a"></div><div><label>Fach</label><input name=subject required></div><div><label>Aufgabe</label><input name=title required></div><div><label>Abgabedatum</label><input type=date name=due_date required></div></div><label>Hinweise / Aufgabenstellung</label><textarea name=description></textarea><button>Hausaufgabe anlegen</button></form></div>'''
    control=''
    if selected:
        task=c.execute("SELECT * FROM homework_tasks WHERE id=? AND school_id=?",(selected,sid)).fetchone()
        if task:
            students=c.execute("SELECT id,display_name FROM users WHERE role='student' AND school_id=? AND class_name=?",(sid,task["class_name"])).fetchall()
            students=sorted(students,key=lambda x:roster_sort_key(x["display_name"],sort))
            rows=[]
            for st in students:
                ck=c.execute("SELECT status,note FROM homework_checks WHERE task_id=? AND student_id=?",(selected,st["id"])).fetchone()
                status=ck["status"] if ck else "Offen"; note=ck["note"] if ck else ""
                opts=''.join(f'<option value="{v}" {"selected" if status==v else ""}>{v}</option>' for v in ("Offen","Erledigt","Nicht erledigt","Entschuldigt"))
                rows.append(f'<tr><td>{html.escape(st["display_name"])}</td><td><select name="status_{st["id"]}">{opts}</select></td><td><input name="note_{st["id"]}" value="{html.escape(note,quote=True)}" placeholder="Notiz (optional)"></td></tr>')
            control=f'''<div class=card><h2>Kontrolle: {html.escape(task["title"])} · {html.escape(task["class_name"])}</h2><p class=muted>{html.escape(task["subject"])} · Abgabe: {html.escape(task["due_date"])}</p><form method=post><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=save><input type=hidden name=task_id value="{selected}"><input type=hidden name=sort value="{sort}"><div class=tablewrap><table><tr><th>Schüler/in</th><th>Erledigung</th><th>Notiz</th></tr>{''.join(rows) or '<tr><td colspan=3>Keine Schüler in dieser Klasse angelegt.</td></tr>'}</table></div><button>Kontrolle speichern</button></form></div>'''
    selector=f'''<div class=card><h2>Vorhandene Hausaufgaben kontrollieren</h2><form method=get><div class=row><div><label>Hausaufgabe</label><select name=task_id>{task_opts}</select></div><div><label>Sortierung</label><select name=sort><option value=last {"selected" if sort=="last" else ""}>Nach Nachname</option><option value=first {"selected" if sort=="first" else ""}>Nach Vorname</option></select></div></div><button>Klassenliste öffnen</button></form></div>'''
    return shell("Hausaufgaben", "Aufgaben anlegen und Erledigung klassenweise kontrollieren.", form+selector+control)

@app.route("/materials", methods=["GET", "POST"])
@roles("teacher", "student")
def materials():
    c=db(); u=current_user(); sid=u["school_id"]
    if request.method == "POST":
        if u["role"] != "teacher": abort(403)
        action=request.form.get("action", "create")
        if action == "create":
            cls=request.form.get("class_name", "").strip(); subject=request.form.get("subject", "").strip()
            title=request.form.get("title", "").strip(); desc=request.form.get("description", "").strip()
            if not all((cls,subject,title)): flash("Bitte Klasse, Fach und Unterrichtsmittel angeben.")
            else:
                c.execute("INSERT INTO material_items(school_id,class_name,subject,title,description,created_at) VALUES(?,?,?,?,?,?)",(sid,cls,subject,title,desc,date.today().isoformat()))
                c.commit(); flash("Unterrichtsmittel wurde angelegt.")
            return redirect("/materials")
        item_id=request.form.get("item_id",type=int)
        item=c.execute("SELECT * FROM material_items WHERE id=? AND school_id=?",(item_id,sid)).fetchone()
        if not item: abort(404)
        students=c.execute("SELECT id FROM users WHERE role='student' AND school_id=? AND class_name=?",(sid,item["class_name"])).fetchall()
        for st in students:
            status=request.form.get(f"status_{st['id']}","Nicht dabei")
            if status not in ("Dabei","Nicht dabei","Entschuldigt"): status="Nicht dabei"
            note=request.form.get(f"note_{st['id']}","").strip()
            c.execute("INSERT INTO material_checks(material_id,student_id,status,note) VALUES(?,?,?,?) ON CONFLICT(material_id,student_id) DO UPDATE SET status=excluded.status,note=excluded.note",(item_id,st["id"],status,note))
        c.commit(); flash("Materialkontrolle wurde gespeichert.")
        return redirect(url_for("materials",item_id=item_id,sort=request.form.get("sort","last")))

    sort=request.args.get("sort","last")
    if sort not in ("last","first"): sort="last"
    selected=request.args.get("item_id",type=int)
    if u["role"] == "student":
        items=c.execute("SELECT * FROM material_items WHERE school_id=? AND class_name=? ORDER BY id DESC",(sid,u["class_name"] or "")).fetchall()
        rows=[]
        for it in items:
            ck=c.execute("SELECT status,note FROM material_checks WHERE material_id=? AND student_id=?",(it["id"],u["id"])).fetchone()
            rows.append(f'<tr><td>{html.escape(it["subject"])}</td><td>{html.escape(it["title"])}</td><td>{html.escape(it["description"] or "–")}</td><td>{html.escape(ck["status"] if ck else "Noch nicht kontrolliert")}</td></tr>')
        body='<div class=card><h2>Meine Unterrichtsmittel</h2><div class=tablewrap><table><tr><th>Fach</th><th>Material</th><th>Hinweise</th><th>Kontrolle</th></tr>'+(''.join(rows) or '<tr><td colspan=4>Keine Materiallisten vorhanden.</td></tr>')+'</table></div></div>'
        return shell("Unterrichtsmittel", "Benötigte Materialien und Kontrollstatus.", body)

    items=c.execute("SELECT * FROM material_items WHERE school_id=? ORDER BY id DESC",(sid,)).fetchall()
    item_opts=''.join(f'<option value="{it["id"]}" {"selected" if it["id"]==selected else ""}>{html.escape(it["class_name"])} · {html.escape(it["subject"])} · {html.escape(it["title"])}</option>' for it in items)
    form=f'''<div class=card><h2>Unterrichtsmittel anlegen</h2><form method=post><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=create><div class=row><div><label>Klasse</label><input name=class_name required></div><div><label>Fach</label><input name=subject required></div><div><label>Material</label><input name=title required placeholder="z. B. Matheheft, Buch, Zirkel"></div></div><label>Hinweise</label><textarea name=description placeholder="z. B. Buch Seite 35 mitbringen"></textarea><button>Materialliste anlegen</button></form></div>'''
    control=''
    if selected:
        item=c.execute("SELECT * FROM material_items WHERE id=? AND school_id=?",(selected,sid)).fetchone()
        if item:
            students=c.execute("SELECT id,display_name FROM users WHERE role='student' AND school_id=? AND class_name=?",(sid,item["class_name"])).fetchall()
            students=sorted(students,key=lambda x:roster_sort_key(x["display_name"],sort))
            rows=[]
            for st in students:
                ck=c.execute("SELECT status,note FROM material_checks WHERE material_id=? AND student_id=?",(selected,st["id"])).fetchone()
                status=ck["status"] if ck else "Nicht dabei"; note=ck["note"] if ck else ""
                opts=''.join(f'<option value="{v}" {"selected" if status==v else ""}>{v}</option>' for v in ("Dabei","Nicht dabei","Entschuldigt"))
                rows.append(f'<tr><td>{html.escape(st["display_name"])}</td><td><select name="status_{st["id"]}">{opts}</select></td><td><input name="note_{st["id"]}" value="{html.escape(note,quote=True)}" placeholder="Notiz (optional)"></td></tr>')
            control=f'''<div class=card><h2>Materialkontrolle: {html.escape(item["title"])} · {html.escape(item["class_name"])}</h2><p class=muted>{html.escape(item["subject"])} · {html.escape(item["description"] or "")}</p><form method=post><input type=hidden name=_csrf value="{csrf()}"><input type=hidden name=action value=save><input type=hidden name=item_id value="{selected}"><input type=hidden name=sort value="{sort}"><div class=tablewrap><table><tr><th>Schüler/in</th><th>Materialstatus</th><th>Notiz</th></tr>{''.join(rows) or '<tr><td colspan=3>Keine Schüler in dieser Klasse angelegt.</td></tr>'}</table></div><button>Materialkontrolle speichern</button></form></div>'''
    selector=f'''<div class=card><h2>Vorhandene Materiallisten kontrollieren</h2><form method=get><div class=row><div><label>Materialliste</label><select name=item_id>{item_opts}</select></div><div><label>Sortierung</label><select name=sort><option value=last {"selected" if sort=="last" else ""}>Nach Nachname</option><option value=first {"selected" if sort=="first" else ""}>Nach Vorname</option></select></div></div><button>Klassenliste öffnen</button></form></div>'''
    return shell("Unterrichtsmittel", "Materiallisten anlegen und pro Schüler kontrollieren.", form+selector+control)


@app.route("/manage/delete/<kind>/<int:item_id>", methods=["POST"])
@roles("teacher")
def delete_school_item(kind, item_id):
    c=db(); sid=session.get("school_id")
    allowed={
        "grade":"grades", "assessment":"assessments", "lesson":"lessons",
        "message":"messages", "attendance":"attendance", "homework":"homework_tasks",
        "material":"material_items", "timetable":"timetable_entries",
        "substitution":"timetable_substitutions", "event":"school_events"
    }
    if kind not in allowed: abort(400)
    table=allowed[kind]
    row=c.execute(f"SELECT id FROM {table} WHERE id=? AND school_id=?",(item_id,sid)).fetchone()
    if not row: abort(404)
    c.execute(f"DELETE FROM {table} WHERE id=? AND school_id=?",(item_id,sid))
    c.commit()
    labels={"grade":"Note","assessment":"Test/Arbeit","lesson":"Klassenbucheintrag",
            "message":"Mitteilung","attendance":"Anwesenheitseintrag","homework":"Hausaufgabe",
            "material":"Unterrichtsmittel","timetable":"Stundenplaneintrag",
            "substitution":"Vertretung","event":"Kalendertermin"}
    flash(labels[kind]+" wurde gelöscht.")
    return redirect(request.form.get("return_to") or "/")

@app.route("/grades/edit/<int:grade_id>", methods=["GET", "POST"])
@roles("teacher")
def edit_grade(grade_id):
    c=db(); sid=session.get("school_id")
    r=c.execute("SELECT g.*,u.display_name FROM grades g JOIN users u ON u.id=g.student_id WHERE g.id=? AND g.school_id=?",(grade_id,sid)).fetchone()
    if not r: abort(404)
    if request.method=="POST":
        title=request.form.get("title","").strip(); kind=request.form.get("kind","")
        try: grade=float(request.form.get("grade","").replace(",",".")); weight=float(request.form.get("weight","1").replace(",","."))
        except ValueError: grade=0; weight=0
        if not title or kind not in ("Mündlich","Test","Klassenarbeit","Sonstiges") or not 1<=grade<=6 or weight<=0: flash("Bitte gültige Angaben eintragen.")
        else:
            c.execute("UPDATE grades SET title=?,kind=?,grade=?,weight=? WHERE id=? AND school_id=?",(title,kind,grade,weight,grade_id,sid)); c.commit(); flash("Note aktualisiert."); return redirect(url_for("grades",subject=r["subject"]))
    body="""<div class=card><h2>Note bearbeiten – {name}</h2><form method=post><input type=hidden name=_csrf value="{csrf}"><label>Leistung</label><input name=title value="{title}" required><label>Art</label><select name=kind>{kinds}</select><label>Note</label><input name=grade type=number min=1 max=6 step=.1 value="{grade}" required><label>Gewichtung</label><input name=weight type=number min=.1 step=.1 value="{weight}" required><button>Änderungen speichern</button> <a class=btn href=/grades>Abbrechen</a></form></div>""".format(name=html.escape(r["display_name"]),csrf=csrf(),title=html.escape(r["title"],quote=True),kinds="".join("<option {}>{}</option>".format("selected" if r["kind"]==k else "",k) for k in ("Klassenarbeit","Test","Mündlich","Sonstiges")),grade=r["grade"],weight=r["weight"])
    return shell("Note bearbeiten","Vorhandene Note ändern.",body)

@app.route("/assessments/edit/<int:assessment_id>", methods=["GET", "POST"])
@roles("teacher")
def edit_assessment(assessment_id):
    c=db(); sid=session.get("school_id")
    r=c.execute("SELECT * FROM assessments WHERE id=? AND school_id=?",(assessment_id,sid)).fetchone()
    if not r: abort(404)
    if request.method=="POST":
        vals=(request.form.get("class_name","").strip(),request.form.get("subject","").strip(),request.form.get("title","").strip(),request.form.get("assessment_date",""),request.form.get("kind","Test"),1 if request.form.get("announced")=="yes" else 0,request.form.get("description",""),assessment_id,sid)
        if not all(vals[:4]): flash("Bitte Pflichtfelder ausfüllen.")
        else: c.execute("UPDATE assessments SET class_name=?,subject=?,title=?,assessment_date=?,kind=?,announced=?,description=? WHERE id=? AND school_id=?",vals); c.commit(); flash("Termin aktualisiert."); return redirect("/assessments")
    body="""<div class=card><h2>Termin bearbeiten</h2><form method=post><input type=hidden name=_csrf value="{csrf}"><div class=row><div><label>Klasse</label><input name=class_name value="{cls}" required></div><div><label>Fach</label><input name=subject value="{subject}" required></div><div><label>Titel</label><input name=title value="{title}" required></div><div><label>Datum</label><input type=date name=assessment_date value="{day}" required></div><div><label>Art</label><input name=kind value="{kind}"></div><div><label>Sichtbarkeit</label><select name=announced><option value=yes {yes}>Angekündigt</option><option value=no {no}>Unangekündigt – nur Lehrer</option></select></div></div><label>Hinweise</label><textarea name=description>{desc}</textarea><button>Änderungen speichern</button> <a class=btn href=/assessments>Abbrechen</a></form></div>""".format(csrf=csrf(),cls=html.escape(r["class_name"],quote=True),subject=html.escape(r["subject"],quote=True),title=html.escape(r["title"],quote=True),day=r["assessment_date"],kind=html.escape(r["kind"],quote=True),yes="selected" if r["announced"] else "",no="selected" if not r["announced"] else "",desc=html.escape(r["description"] or ""))
    return shell("Termin bearbeiten","Prüfungstermin ändern.",body)

@app.route("/timetable", methods=["GET", "POST"])
@roles("teacher", "student")
def timetable():
    c=db(); u=current_user(); sid=u["school_id"]
    days=["Montag","Dienstag","Mittwoch","Donnerstag","Freitag"]
    selected_date=request.values.get("date", date.today().isoformat())
    try:
        selected_weekday=date.fromisoformat(selected_date).weekday()
    except ValueError:
        selected_date=date.today().isoformat(); selected_weekday=date.today().weekday()
    selected_day=date.fromisoformat(selected_date)
    week_type="A" if selected_day.isocalendar().week % 2 else "B"
    week_monday=selected_day-timedelta(days=selected_day.weekday())
    teachers=c.execute("SELECT id,display_name FROM users WHERE role='teacher' AND school_id=? ORDER BY display_name",(sid,)).fetchall()
    classes=[r["name"] for r in c.execute("SELECT name FROM school_classes WHERE school_id=? UNION SELECT DISTINCT class_name AS name FROM timetable_entries WHERE school_id=? ORDER BY name",(sid,sid)).fetchall()]
    if u["role"]=="student":
        view="class"; cls=u["class_name"] or ""
    else:
        view=request.values.get("view","teacher")
        if view not in ("teacher","class"): view="teacher"
        cls=request.values.get("class_name","").strip() or (classes[0] if classes and view=="class" else "")
    if request.method=="POST":
        if u["role"]!="teacher": abort(403)
        cls=request.form.get("class_name","").strip()
        try: day=int(request.form.get("weekday","-1")); period=int(request.form.get("period","0")); tid=int(request.form.get("teacher_id","0"))
        except ValueError: day=-1; period=0; tid=0
        start=request.form.get("start_time","").strip(); end=request.form.get("end_time","").strip(); subject=request.form.get("subject","").strip(); room=request.form.get("room","").strip()
        teacher=c.execute("SELECT display_name FROM users WHERE id=? AND role='teacher' AND school_id=?",(tid,sid)).fetchone()
        error=None
        if not cls or day not in range(5) or not 1<=period<=12 or not start or not end or end<=start or not subject or not teacher:
            error="Bitte Klasse, Zeit, Fach und eine Lehrkraft aus dieser Schule auswählen."
        else:
            overlaps="(start_time < ? AND end_time > ?)"
            conflicts=c.execute(f"SELECT * FROM timetable_entries WHERE school_id=? AND weekday=? AND week_type=? AND ({overlaps} OR (class_name=? AND period=?)) AND (class_name=? OR teacher_id=? OR (?<>'' AND room=?))",(sid,day,request.form.get("week_type","A"),end,start,cls,period,cls,tid,room,room)).fetchall()
            if conflicts:
                conflict=conflicts[0]
                if conflict["class_name"]==cls: error=f"Konflikt: {cls} hat in diesem Zeitraum bereits Unterricht."
                elif conflict["teacher_id"]==tid: error=f"Konflikt: {teacher['display_name']} unterrichtet bereits eine andere Klasse."
                else: error=f"Konflikt: Raum {room} ist bereits belegt."
        if error: flash(error)
        else:
            c.execute("INSERT INTO timetable_entries(school_id,class_name,weekday,period,start_time,end_time,subject,teacher,teacher_id,room,note,week_type) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(sid,cls,day,period,start,end,subject,teacher["display_name"],tid,room,request.form.get("note","").strip(),request.form.get("week_type","A") if request.form.get("week_type") in ("A","B") else "A"))
            c.execute("INSERT OR IGNORE INTO school_classes(school_id,name) VALUES(?,?)",(sid,cls)); c.commit(); flash("Stundenplaneintrag gespeichert. Lehrer- und Klassenplan werden daraus automatisch angezeigt.")
        return redirect(url_for("timetable",view="class",class_name=cls,edit="1"))

    edit_mode=request.args.get("edit")=="1" and u["role"]=="teacher"
    if u["role"]=="student":
        rows=c.execute("SELECT * FROM timetable_entries WHERE school_id=? AND class_name=? AND week_type=? ORDER BY weekday,period",(sid,cls,week_type)).fetchall()
        heading=f"Klassenstundenplan · {cls or 'ohne Klasse'}"
    elif view=="teacher":
        rows=c.execute("SELECT * FROM timetable_entries WHERE school_id=? AND week_type=? ORDER BY weekday,period",(sid,week_type)).fetchall()
        heading=f"Mein Stundenplan · {u['display_name']}"
    else:
        rows=c.execute("SELECT * FROM timetable_entries WHERE school_id=? AND class_name=? AND week_type=? ORDER BY weekday,period",(sid,cls,week_type)).fetchall() if cls else []
        heading=f"Klassenstundenplan · {cls or '–'}"
    # Jede Stunde erhält ihr echtes Kalenderdatum innerhalb der angezeigten Woche.
    displayed=[]
    for row in rows:
        item=dict(row)
        lesson_day=week_monday+timedelta(days=int(row["weekday"]))
        lesson_day_iso=lesson_day.isoformat()
        sub=c.execute("SELECT * FROM timetable_substitutions WHERE school_id=? AND entry_id=? AND lesson_date=?",(sid,row["id"],lesson_day_iso)).fetchone()
        if sub and sub["cancelled"]:
            continue
        if sub:
            item["original_teacher"]=item.get("teacher") or ""
            item["original_room"]=item.get("room") or ""
            item["teacher"]=sub["substitute_teacher"] or item["teacher"]
            item["room"]=sub["substitute_room"] or item["room"]
            item["substitution_note"]=sub["note"] or ""
            item["is_substitution"]=True
        else:
            item["substitution_note"]=""; item["is_substitution"]=False
        if u["role"]=="teacher" and view=="teacher":
            effective_tid=(sub["substitute_teacher_id"] if sub and sub["substitute_teacher_id"] else item.get("teacher_id"))
            effective_name=item.get("teacher") or ""
            if effective_tid!=u["id"] and effective_name!=u["display_name"]:
                continue
        displayed.append(item)
    rows=displayed
    class_options=''.join(f'<option value="{html.escape(x,quote=True)}" {"selected" if x==cls else ""}>{html.escape(x)}</option>' for x in classes)
    chooser=''
    if u["role"]=="teacher":
        chooser=f'''<div class="card"><form method="get" class="row"><div><label>Ansicht</label><select name="view"><option value="teacher" {"selected" if view=="teacher" else ""}>Mein Lehrer-Stundenplan</option><option value="class" {"selected" if view=="class" else ""}>Stundenplan einer Klasse</option></select></div><div><label>Klasse (nur Klassenansicht)</label><select name="class_name"><option value="">Klasse auswählen</option>{class_options}</select></div><div><label>Datum für Vertretungen</label><input type="date" name="date" value="{html.escape(selected_date,quote=True)}"></div><div style="align-self:end"><button>Plan anzeigen</button></div></form></div>'''
    mode_link=(f'<a class="btn" href="{url_for("timetable",view=view,class_name=cls,date=selected_date)}">Ansichtsmodus</a>' if edit_mode else f'<a class="btn" href="{url_for("timetable",view=view,class_name=cls,edit=1,date=selected_date)}">✎ Bearbeitungsmodus</a>') if u["role"]=="teacher" and view=="class" and cls else ""
    add_form=""
    if edit_mode and view=="class" and cls:
        day_opts=''.join(f'<option value="{i}">{d}</option>' for i,d in enumerate(days))
        teacher_opts=''.join(f'<option value="{t["id"]}">{html.escape(t["display_name"])}</option>' for t in teachers)
        add_form=f'''<div class="card"><h2>Neue Unterrichtsstunde</h2><form method="post"><input type="hidden" name="_csrf" value="{csrf()}"><input type="hidden" name="class_name" value="{html.escape(cls,quote=True)}"><div class="row"><div><label>Woche</label><select name="week_type"><option value="A">A-Woche</option><option value="B">B-Woche</option></select></div><div><label>Wochentag</label><select name="weekday">{day_opts}</select></div><div><label>Stunde</label><input name="period" type="number" min="1" max="12" required></div><div><label>Beginn</label><input name="start_time" type="time" required></div><div><label>Ende</label><input name="end_time" type="time" required></div><div><label>Fach</label><input name="subject" required></div><div><label>Lehrkraft</label><select name="teacher_id" required><option value="">Lehrkraft auswählen</option>{teacher_opts}</select></div><div><label>Raum</label><input name="room"></div><div><label>Hinweis</label><input name="note"></div></div><button>Stunde hinzufügen</button></form></div>'''
    max_period=max([int(r["period"]) for r in rows],default=6); by={(int(r["weekday"]),int(r["period"])):r for r in rows}
    head=''.join(f'<th>{d}</th>' for d in days); grid_rows=[]
    for period in range(1,max_period+1):
        cells=[]
        for day in range(5):
            r=by.get((day,period))
            if not r: cells.append('<td class="empty-period">—</td>'); continue
            lesson_date=selected_date if day==selected_weekday else date.today().isoformat()
            actions=f'<a class="lesson-open" href="{url_for("lesson_control",entry_id=r["id"],lesson_date=lesson_date)}">Stunde öffnen →</a>'
            if edit_mode: actions+=f'<br><a class="small-link" href="{url_for("edit_timetable_entry",entry_id=r["id"])}">Bearbeiten</a><form method="post" action="{url_for("delete_school_item",kind="timetable",item_id=r["id"])}" onsubmit="return confirm(&quot;Unterrichtsstunde wirklich endgültig löschen?&quot;)"><input type="hidden" name="_csrf" value="{csrf()}"><input type="hidden" name="return_to" value="{html.escape(url_for("timetable",view="class",class_name=cls,edit=1,date=selected_date),quote=True)}"><button type="submit" style="background:#a83d50;padding:5px 9px;margin-top:5px">Stunde löschen</button></form>'
            sub_badge='<span class="pill" style="background:#b42335;color:white">Vertretung</span>' if r.get("is_substitution") else ''
            sub_note=f'<span>{html.escape(r.get("substitution_note") or "")}</span>' if r.get("substitution_note") else ''
            card_style=' style="border:2px solid #e04452;background:#54202b;color:#fff"' if r.get("is_substitution") else ''
            teacher_line=f'<span>{html.escape(r["teacher"] or "")}</span>'
            if r.get("is_substitution") and r.get("original_teacher"):
                teacher_line=f'<span><b>{html.escape(r["teacher"] or "")}</b> <small>(statt {html.escape(r["original_teacher"])})</small></span>'
            cells.append(f'<td><div class="lesson-card"{card_style}><b>{html.escape(r["subject"])}</b>{sub_badge}<span>{html.escape(r["start_time"])}–{html.escape(r["end_time"])} · Raum {html.escape(r["room"] or "–")}</span>{teacher_line}{sub_note}{actions}</div></td>')
        grid_rows.append(f'<tr><th class="period-head">{period}. Stunde</th>{"".join(cells)}</tr>')
    weekday_label = days[selected_weekday] if selected_weekday < 5 else "Wochenende"
    grid=f'''<div class="card"><h2>{html.escape(heading)}</h2><p class="muted">Vertretungsstand für {html.escape(selected_date)} · {weekday_label} · {week_type}-Woche</p><div class="tablewrap timetable-wrap"><table class="timetable-grid"><thead><tr><th>Stunde</th>{head}</tr></thead><tbody>{''.join(grid_rows) or '<tr><td colspan="6">Noch keine Stunden eingetragen.</td></tr>'}</tbody></table></div><p class="muted">Lehrerpläne werden automatisch aus den Klassenstundenplänen berechnet.</p></div>'''
    return shell("Stundenplan","Zentrale Planung: Klassenstundenpläne erzeugen automatisch persönliche Lehrerpläne.",chooser+(f'<div>{mode_link}</div>' if mode_link else '')+add_form+grid)

@app.route("/timetable/edit/<int:entry_id>", methods=["GET", "POST"])
@roles("teacher")
def edit_timetable_entry(entry_id):
    c=db(); u=current_user(); sid=u["school_id"]
    r=c.execute("SELECT * FROM timetable_entries WHERE id=? AND school_id=?",(entry_id,sid)).fetchone()
    if not r: abort(404)
    days=["Montag","Dienstag","Mittwoch","Donnerstag","Freitag"]
    teachers=c.execute("SELECT id,display_name FROM users WHERE role='teacher' AND school_id=? ORDER BY display_name",(sid,)).fetchall()
    if request.method=="POST":
        cls=request.form.get("class_name","").strip(); subject=request.form.get("subject","").strip(); room=request.form.get("room","").strip()
        try: day=int(request.form.get("weekday")); period=int(request.form.get("period")); tid=int(request.form.get("teacher_id"))
        except (TypeError,ValueError): day=-1; period=0; tid=0
        start=request.form.get("start_time",""); end=request.form.get("end_time","")
        teacher=c.execute("SELECT display_name FROM users WHERE id=? AND role='teacher' AND school_id=?",(tid,sid)).fetchone()
        conflict=c.execute("SELECT * FROM timetable_entries WHERE school_id=? AND id<>? AND weekday=? AND week_type=? AND ((start_time<? AND end_time>?) OR (class_name=? AND period=?)) AND (class_name=? OR teacher_id=? OR (?<>'' AND room=?)) LIMIT 1",(sid,entry_id,day,request.form.get("week_type","A"),end,start,cls,period,cls,tid,room,room)).fetchone() if teacher and day in range(5) else None
        if not cls or not subject or day not in range(5) or not 1<=period<=12 or not start or not end or end<=start or not teacher:
            flash("Bitte alle Pflichtfelder korrekt ausfüllen.")
        elif conflict: flash("Konflikt erkannt: Klasse, Lehrkraft oder Raum ist zur gleichen Zeit bereits belegt.")
        else:
            c.execute("UPDATE timetable_entries SET class_name=?,weekday=?,period=?,start_time=?,end_time=?,subject=?,teacher=?,teacher_id=?,room=?,note=?,week_type=? WHERE id=? AND school_id=?",(cls,day,period,start,end,subject,teacher["display_name"],tid,room,request.form.get("note",""),request.form.get("week_type","A") if request.form.get("week_type") in ("A","B") else "A",entry_id,sid))
            c.commit(); flash("Stundenplaneintrag aktualisiert."); return redirect(url_for("timetable",view="class",class_name=cls,edit=1))
    day_opts=''.join(f'<option value="{i}" {"selected" if i==r["weekday"] else ""}>{d}</option>' for i,d in enumerate(days))
    teacher_opts=''.join(f'<option value="{t["id"]}" {"selected" if t["id"]==r["teacher_id"] else ""}>{html.escape(t["display_name"])}</option>' for t in teachers)
    body=f'''<div class="card"><h2>Unterrichtsstunde bearbeiten</h2><form method="post"><input type="hidden" name="_csrf" value="{csrf()}"><div class="row"><div><label>Klasse</label><input name="class_name" value="{html.escape(r["class_name"],quote=True)}" required></div><div><label>Woche</label><select name="week_type"><option value="A" {"selected" if r["week_type"]=="A" else ""}>A-Woche</option><option value="B" {"selected" if r["week_type"]=="B" else ""}>B-Woche</option></select></div><div><label>Wochentag</label><select name="weekday">{day_opts}</select></div><div><label>Stunde</label><input name="period" type="number" min="1" max="12" value="{r["period"]}" required></div><div><label>Beginn</label><input name="start_time" type="time" value="{r["start_time"]}" required></div><div><label>Ende</label><input name="end_time" type="time" value="{r["end_time"]}" required></div><div><label>Fach</label><input name="subject" value="{html.escape(r["subject"],quote=True)}" required></div><div><label>Lehrkraft</label><select name="teacher_id" required>{teacher_opts}</select></div><div><label>Raum</label><input name="room" value="{html.escape(r["room"] or "",quote=True)}"></div><div><label>Hinweis</label><input name="note" value="{html.escape(r["note"] or "",quote=True)}"></div></div><button>Änderungen speichern</button></form></div>'''
    return shell("Stundenplan bearbeiten","Änderungen werden automatisch in den Lehrer- und Klassenplänen sichtbar.",body)

@app.route("/substitutions", methods=["GET","POST"])
@roles("teacher")
def substitutions():
    c=db(); u=current_user(); sid=u["school_id"]
    if request.method=="POST":
        eid=request.form.get("entry_id",type=int); day=request.form.get("lesson_date",""); tid=request.form.get("substitute_teacher_id",type=int); room=request.form.get("room","").strip(); cancelled=1 if request.form.get("cancelled")=="yes" else 0
        entry=c.execute("SELECT * FROM timetable_entries WHERE id=? AND school_id=?",(eid,sid)).fetchone()
        teacher=c.execute("SELECT display_name FROM users WHERE id=? AND role='teacher' AND school_id=?",(tid,sid)).fetchone() if tid else None
        if not entry or not day or (not cancelled and not teacher):
            flash("Bitte Stunde, Datum und ggf. Vertretungslehrkraft auswählen.")
        else:
            conflict=None
            if not cancelled and teacher and tid != entry["teacher_id"]:
                try: weekday=date.fromisoformat(day).weekday()
                except ValueError: weekday=-1
                if weekday in range(5):
                    conflict=c.execute("SELECT 1 FROM timetable_entries t LEFT JOIN timetable_substitutions s ON s.entry_id=t.id AND s.lesson_date=? WHERE t.school_id=? AND t.id<>? AND t.weekday=? AND t.start_time<? AND t.end_time>? AND (COALESCE(s.substitute_teacher_id,t.teacher_id)=?) AND COALESCE(s.cancelled,0)=0 LIMIT 1",(day,sid,eid,weekday,entry["end_time"],entry["start_time"],tid)).fetchone()
            if conflict:
                flash("Konflikt: Die Vertretungslehrkraft hat zu dieser Zeit bereits Unterricht.")
                return redirect(url_for("substitutions"))
            c.execute("INSERT INTO timetable_substitutions(school_id,entry_id,lesson_date,substitute_teacher_id,substitute_teacher,substitute_room,cancelled,note) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(entry_id,lesson_date) DO UPDATE SET substitute_teacher_id=excluded.substitute_teacher_id,substitute_teacher=excluded.substitute_teacher,substitute_room=excluded.substitute_room,cancelled=excluded.cancelled,note=excluded.note",(sid,eid,day,tid,teacher["display_name"] if teacher else "",room,cancelled,request.form.get("note","")))
            c.commit(); flash("Vertretungsplan aktualisiert.")
        return redirect(url_for("substitutions"))
    entries=c.execute("SELECT id,class_name,weekday,period,subject,start_time,end_time,teacher,room FROM timetable_entries WHERE school_id=? ORDER BY class_name,weekday,period",(sid,)).fetchall()
    teachers=c.execute("SELECT id,display_name FROM users WHERE role='teacher' AND school_id=? ORDER BY display_name",(sid,)).fetchall()
    eopts=''.join(f'<option value="{r["id"]}">{html.escape(r["class_name"])} · { ["Mo","Di","Mi","Do","Fr"][r["weekday"]] } · {r["period"]}. Std. · {html.escape(r["subject"])}</option>' for r in entries)
    topts=''.join(f'<option value="{t["id"]}">{html.escape(t["display_name"])}</option>' for t in teachers)
    rows=c.execute("SELECT s.*,t.class_name,t.subject,t.period,t.teacher,t.room FROM timetable_substitutions s JOIN timetable_entries t ON t.id=s.entry_id WHERE s.school_id=? ORDER BY s.lesson_date DESC",(sid,)).fetchall()
    table=''.join(f'<tr><td>{r["lesson_date"]}</td><td>{html.escape(r["class_name"])}</td><td>{r["period"]}. · {html.escape(r["subject"])}</td><td>{"Entfällt" if r["cancelled"] else html.escape(r["substitute_teacher"] or r["teacher"] or "–")}</td><td>{html.escape(r["substitute_room"] or r["room"] or "–")}</td></tr>' for r in rows)
    body=f'''<div class="card"><h2>Vertretung oder Ausfall eintragen</h2><form method="post"><input type="hidden" name="_csrf" value="{csrf()}"><div class="row"><div><label>Unterrichtsstunde</label><select name="entry_id" required>{eopts}</select></div><div><label>Datum</label><input type="date" name="lesson_date" value="{date.today().isoformat()}" required></div><div><label>Vertretungslehrkraft</label><select name="substitute_teacher_id"><option value="">Auswählen</option>{topts}</select></div><div><label>Neuer Raum</label><input name="room"></div><div><label>Hinweis</label><input name="note"></div><div><label class="checkcell"><input type="checkbox" name="cancelled" value="yes"> Unterricht fällt aus</label></div></div><button>Änderung veröffentlichen</button></form></div><div class="card"><h2>Aktuelle Vertretungen</h2><div class="tablewrap"><table><tr><th>Datum</th><th>Klasse</th><th>Stunde/Fach</th><th>Lehrkraft</th><th>Raum</th></tr>{table or '<tr><td colspan="5">Noch keine Vertretungen eingetragen.</td></tr>'}</table></div></div>'''
    return shell("Vertretungsplan","Änderungen werden aus dem zentralen Stundenplan abgeleitet.",body)

@app.route("/calendar", methods=["GET","POST"])
@roles("teacher","student")
def calendar():
    c=db(); u=current_user(); sid=u["school_id"]
    if request.method=="POST":
        if u["role"]!="teacher": abort(403)
        title=request.form.get("title","").strip(); day=request.form.get("event_date",""); kind=request.form.get("event_type","Termin"); cls=request.form.get("class_name","").strip(); desc=request.form.get("description","").strip()
        if not title or not day: flash("Titel und Datum sind erforderlich.")
        else: c.execute("INSERT INTO school_events(school_id,title,event_date,event_type,class_name,description,created_by) VALUES(?,?,?,?,?,?,?)",(sid,title,day,kind,cls,desc,u["id"])); c.commit(); flash("Termin gespeichert.")
        return redirect(url_for("calendar"))
    if u["role"]=="student": rows=c.execute("SELECT * FROM school_events WHERE school_id=? AND (class_name='' OR class_name=?) ORDER BY event_date",(sid,u["class_name"] or "")).fetchall()
    else: rows=c.execute("SELECT * FROM school_events WHERE school_id=? ORDER BY event_date",(sid,)).fetchall()
    table=''.join(f'<tr><td>{r["event_date"]}</td><td>{html.escape(r["event_type"])}</td><td>{html.escape(r["title"])}</td><td>{html.escape(r["class_name"] or "Alle")}</td><td>{html.escape(r["description"] or "")}</td>{("<td><a class=small-link href=/calendar/edit/"+str(r["id"])+">Bearbeiten</a><form method=post action=/calendar/delete/"+str(r["id"])+"><input type=hidden name=_csrf value=\""+csrf()+"\"><button>Löschen</button></form></td>") if u["role"]=="teacher" else ""}</tr>' for r in rows)
    form=''
    if u["role"]=="teacher":
        classes=c.execute("SELECT name FROM school_classes WHERE school_id=? ORDER BY name",(sid,)).fetchall(); opts=''.join(f'<option>{html.escape(x["name"])}</option>' for x in classes)
        form=f'''<div class="card"><h2>Neuen Termin anlegen</h2><form method="post"><input type="hidden" name="_csrf" value="{csrf()}"><div class="row"><div><label>Titel</label><input name="title" required></div><div><label>Datum</label><input type="date" name="event_date" required></div><div><label>Art</label><select name="event_type"><option>Termin</option><option>Klassenarbeit</option><option>Test</option><option>Ausflug</option><option>Veranstaltung</option><option>Ferien</option></select></div><div><label>Klasse</label><select name="class_name"><option value="">Alle Klassen</option>{opts}</select></div><div><label>Beschreibung</label><input name="description"></div></div><button>Termin speichern</button></form></div>'''
    return shell("Schulkalender","Schulweite und klassenspezifische Termine.",form+f'<div class="card"><div class="tablewrap"><table><tr><th>Datum</th><th>Art</th><th>Titel</th><th>Klasse</th><th>Beschreibung</th>{"<th>Aktion</th>" if u["role"]=="teacher" else ""}</tr>{table or "<tr><td colspan=6>Keine Termine vorhanden.</td></tr>"}</table></div></div>')

@app.route("/calendar/edit/<int:event_id>", methods=["GET","POST"])
@roles("teacher")
def edit_calendar_event(event_id):
    c=db(); sid=current_user()["school_id"]
    event=c.execute("SELECT * FROM school_events WHERE id=? AND school_id=?",(event_id,sid)).fetchone()
    if not event: abort(404)
    if request.method=="POST":
        title=request.form.get("title","").strip(); day=request.form.get("event_date",""); kind=request.form.get("event_type","Termin"); cls=request.form.get("class_name","").strip(); desc=request.form.get("description","").strip()
        if not title or not day: flash("Titel und Datum sind erforderlich.")
        else:
            c.execute("UPDATE school_events SET title=?,event_date=?,event_type=?,class_name=?,description=? WHERE id=? AND school_id=?",(title,day,kind,cls,desc,event_id,sid)); c.commit(); flash("Termin aktualisiert."); return redirect(url_for("calendar"))
    body=f'''<div class="card"><h2>Termin bearbeiten</h2><form method="post"><input type="hidden" name="_csrf" value="{csrf()}"><div class="row"><div><label>Titel</label><input name="title" value="{html.escape(event["title"],quote=True)}" required></div><div><label>Datum</label><input type="date" name="event_date" value="{event["event_date"]}" required></div><div><label>Art</label><input name="event_type" value="{html.escape(event["event_type"],quote=True)}"></div><div><label>Klasse</label><input name="class_name" value="{html.escape(event["class_name"] or "",quote=True)}"></div><div><label>Beschreibung</label><input name="description" value="{html.escape(event["description"] or "",quote=True)}"></div></div><button>Änderungen speichern</button></form></div>'''
    return shell("Termin bearbeiten","Schulkalender",body)

@app.route("/calendar/delete/<int:event_id>", methods=["POST"])
@roles("teacher")
def delete_calendar_event(event_id):
    c=db(); c.execute("DELETE FROM school_events WHERE id=? AND school_id=?",(event_id,current_user()["school_id"])); c.commit(); flash("Termin gelöscht."); return redirect(url_for("calendar"))

@app.route("/lesson/<int:entry_id>", methods=["GET", "POST"])
@roles("teacher", "student")
def lesson_control(entry_id):
    c=db(); u=current_user(); sid=u["school_id"]
    entry=c.execute("SELECT * FROM timetable_entries WHERE id=? AND school_id=?",(entry_id,sid)).fetchone()
    if not entry: abort(404)
    if u["role"]=="student" and entry["class_name"]!=(u["class_name"] or ""): abort(403)
    lesson_day=request.values.get("lesson_date",date.today().isoformat())
    if u["role"]=="teacher":
        assigned = entry["teacher_id"] == u["id"] or (entry["teacher_id"] is None and entry["teacher"] == u["display_name"])
        if not assigned:
            assigned = c.execute("SELECT 1 FROM timetable_substitutions WHERE school_id=? AND entry_id=? AND lesson_date=? AND substitute_teacher_id=? AND cancelled=0", (sid, entry_id, lesson_day, u["id"])).fetchone() is not None
        if not assigned: abort(403)
    if u["role"]=="teacher" and request.method=="POST":
        lesson_day=request.form.get("lesson_date",date.today().isoformat())
        students=c.execute("SELECT id,display_name FROM users WHERE role='student' AND school_id=? AND class_name=? ORDER BY display_name",(sid,entry["class_name"])).fetchall()
        for st in students:
            present=request.form.get(f'present_{st["id"]}')=="yes"
            category="" if present else request.form.get(f'reason_{st["id"]}',"Fehlt")
            note="" if present else request.form.get(f'note_{st["id"]}',"").strip()
            status="Anwesend" if present else ("Verspätet" if category=="Verspätung" else "Fehlt")
            old=c.execute("SELECT id FROM attendance WHERE student_id=? AND lesson_date=? AND subject=? AND school_id=? ORDER BY id DESC LIMIT 1",(st["id"],lesson_day,entry["subject"],sid)).fetchone()
            if old:
                c.execute("UPDATE attendance SET status=?,reason_category=?,note=? WHERE id=?",(status,category,note,old["id"]))
            else:
                c.execute("INSERT INTO attendance(student_id,lesson_date,subject,status,note,school_id,reason_category) VALUES(?,?,?,?,?,?,?)",(st["id"],lesson_day,entry["subject"],status,note,sid,category))
        topic=request.form.get("topic","").strip(); homework=request.form.get("homework","").strip(); due=request.form.get("due_date","").strip()
        if topic or homework:
            existing_lesson=c.execute("SELECT id FROM lessons WHERE school_id=? AND class_name=? AND lesson_date=? AND subject=? ORDER BY id DESC LIMIT 1",(sid,entry["class_name"],lesson_day,entry["subject"])).fetchone()
            if existing_lesson:
                c.execute("UPDATE lessons SET topic=?,homework=? WHERE id=? AND school_id=?",(topic or "Unterricht",homework,existing_lesson["id"],sid))
            else:
                c.execute("INSERT INTO lessons(class_name,lesson_date,subject,topic,homework,school_id) VALUES(?,?,?,?,?,?)",(entry["class_name"],lesson_day,entry["subject"],topic or "Unterricht",homework,sid))
        if homework and due:
            cur=c.execute("INSERT INTO homework_tasks(school_id,class_name,subject,title,due_date,description,created_at) VALUES(?,?,?,?,?,?,?)",(sid,entry["class_name"],entry["subject"],homework[:120],due,homework,date.today().isoformat()))
            for st in students:
                c.execute("INSERT OR IGNORE INTO homework_checks(task_id,student_id,status) VALUES(?,?,'Offen')",(cur.lastrowid,st["id"]))
        material=request.form.get("material","").strip()
        if material:
            cur=c.execute("INSERT INTO material_items(school_id,class_name,subject,title,description,created_at) VALUES(?,?,?,?,?,?)",(sid,entry["class_name"],entry["subject"],material,request.form.get("material_note","").strip(),date.today().isoformat()))
            for st in students:
                c.execute("INSERT OR IGNORE INTO material_checks(material_id,student_id,status) VALUES(?,?,'Nicht dabei')",(cur.lastrowid,st["id"]))
        # Bestehende Materialkontrollen dieser Unterrichtsklasse aktualisieren.
        for st in students:
            for mid in request.form.getlist(f'material_ids_{st["id"]}'):
                status=request.form.get(f'material_status_{mid}_{st["id"]}', 'Nicht dabei')
                if status not in ('Dabei','Nicht dabei','Entschuldigt'): status='Nicht dabei'
                c.execute("UPDATE material_checks SET status=? WHERE material_id=? AND student_id=? AND material_id IN (SELECT id FROM material_items WHERE school_id=? AND class_name=?)",(status,int(mid),st["id"],sid,entry["class_name"]))
        c.commit(); flash("Unterricht, Anwesenheit, Hausaufgaben und Materialkontrollen wurden gespeichert.")
        return redirect(url_for("lesson_control",entry_id=entry_id,lesson_date=lesson_day))

    students=c.execute("SELECT id,display_name FROM users WHERE role='student' AND school_id=? AND class_name=? ORDER BY display_name",(sid,entry["class_name"])).fetchall()
    attendance_rows=[]
    for st in students:
        rec=c.execute("SELECT status,reason_category,note FROM attendance WHERE student_id=? AND lesson_date=? AND subject=? AND school_id=? ORDER BY id DESC LIMIT 1",(st["id"],lesson_day,entry["subject"],sid)).fetchone()
        present=(not rec or rec["status"] in ("Anwesend","Verspätet"))
        reason=(rec["reason_category"] if rec else "") or "Krankheit"
        note=(rec["note"] if rec else "") or ""
        reasons=''.join(f'<option value="{v}" {"selected" if v==reason else ""}>{v}</option>' for v in ("Krankheit","Entschuldigt","Unentschuldigt","Verspätung","Sonstiges"))
        attendance_rows.append(f'''<tr><td>{html.escape(st["display_name"])}</td><td><label class="checkcell"><input type="checkbox" name="present_{st["id"]}" value="yes" {"checked" if present else ""}> Anwesend</label></td><td><select name="reason_{st["id"]}"><option value="">Grund auswählen</option>{reasons}</select></td><td><input name="note_{st["id"]}" value="{html.escape(note,quote=True)}" placeholder="Bemerkung"></td></tr>''')
    material_rows=c.execute("SELECT m.id,m.title,mc.status,mc.student_id FROM material_items m JOIN material_checks mc ON mc.material_id=m.id WHERE m.school_id=? AND m.class_name=? ORDER BY m.id DESC",(sid,entry["class_name"])).fetchall()
    material_by_student={st["id"]:[] for st in students}
    for mr in material_rows:
        if mr["student_id"] in material_by_student:
            material_by_student[mr["student_id"]].append(mr)
    material_control_rows=[]
    for st in students:
        for mr in material_by_student.get(st["id"],[]):
            opts=''.join(f'<option value="{v}" {"selected" if mr["status"]==v else ""}>{v}</option>' for v in ("Dabei","Nicht dabei","Entschuldigt"))
            material_control_rows.append(f'<tr><td>{html.escape(st["display_name"])}</td><td>{html.escape(mr["title"])}</td><td><input type="hidden" name="material_ids_{st["id"]}" value="{mr["id"]}"><select name="material_status_{mr["id"]}_{st["id"]}">{opts}</select></td></tr>')
    edit_form=""
    if u["role"]=="teacher":
        edit_form=f'''<div class="card"><h2>Stunde dokumentieren</h2><form method="post"><input type="hidden" name="_csrf" value="{csrf()}"><h3>Anwesenheit · {html.escape(entry["class_name"])}</h3><div class="row"><div><label>Unterrichtsdatum</label><input type="date" name="lesson_date" value="{html.escape(lesson_day,quote=True)}" required></div></div><p class="muted">Alle Schüler sind zunächst als anwesend markiert. Entferne das Häkchen bei fehlenden Schülern.</p><div class="tablewrap"><table><tr><th>Schüler/in</th><th>Anwesenheit</th><th>Fehlgrund</th><th>Bemerkung</th></tr>{''.join(attendance_rows) or '<tr><td colspan="4">Für diese Klasse sind noch keine Schüler angelegt.</td></tr>'}</table></div><h3>Unterrichtsinhalt</h3><div class="row"><div><label>Thema der Stunde</label><input name="topic" placeholder="Was wurde behandelt?"></div><div><label>Hausaufgabe / Aufgabe</label><input name="homework" placeholder="Aufgabe eintragen"></div><div><label>Abgabedatum</label><input type="date" name="due_date"></div></div><h3>Unterrichtsmittel</h3><div class="row"><div><label>Benötigtes Material</label><input name="material" placeholder="z. B. Biologiebuch, Heft"></div><div><label>Zusätzlicher Hinweis</label><input name="material_note" placeholder="Kapitel, Seite usw."></div></div><h3>Materialkontrolle für die Klasse</h3><div class="tablewrap"><table><tr><th>Schüler/in</th><th>Material</th><th>Status</th></tr>{''.join(material_control_rows) or '<tr><td colspan="3">Noch keine Materiallisten angelegt. Trage oben ein Material ein und speichere die Stunde.</td></tr>'}</table></div><button>Stunde speichern</button></form></div>'''
    else:
        edit_form='<div class="card"><p>Die Anwesenheitsliste und die Unterrichtsdokumentation können nur von Lehrkräften bearbeitet werden.</p></div>'
    recent=c.execute("SELECT * FROM lessons WHERE school_id=? AND class_name=? AND subject=? AND lesson_date=? ORDER BY id DESC LIMIT 5",(sid,entry["class_name"],entry["subject"],lesson_day)).fetchall()
    recent_html=''.join(f'<tr><td>{html.escape(x["topic"])}</td><td>{html.escape(x["homework"] or "–")}</td></tr>' for x in recent)
    header=f'<div class="card"><div class="pill">{html.escape(entry["class_name"])}</div><h2>{html.escape(entry["subject"])} · {entry["period"]}. Stunde</h2><p class="muted">{html.escape(entry["start_time"])}–{html.escape(entry["end_time"])} · Raum {html.escape(entry["room"] or "–")} · {html.escape(entry["teacher"] or "")}</p><form method="get"><label>Datum</label><input type="date" name="lesson_date" value="{html.escape(lesson_day,quote=True)}"><button>Anzeigen</button></form></div>'
    history=f'<div class="card"><h2>Einträge für diesen Tag</h2><div class="tablewrap"><table><tr><th>Unterrichtsinhalt</th><th>Hausaufgaben</th></tr>{recent_html or "<tr><td colspan=2>Noch kein Unterrichtseintrag.</td></tr>"}</table></div></div>'
    return shell("Unterrichtsstunde", "Klassenbuch und Anwesenheit direkt aus dem Stundenplan.",header+edit_form+history)

@app.errorhandler(403)
def forbidden(e): return "Zugriff verweigert. Für diese Funktion fehlen dir die Rechte.",403
@app.errorhandler(400)
def bad(e): return "Anfrage abgelehnt: "+str(e.description),400

if __name__=="__main__":
    init_db()
    app.run(debug=os.environ.get("SCHULPORTAL_DEBUG", "0") == "1")
