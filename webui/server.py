"""番茄小说下载器 · 网页控制台（浅色两步式，纯标准库）。

流程对齐常见形态：
  提交页  → 拿到任务ID
  查询页  → 输入任务ID查询
  结果页  → 下载完成 → 立即下载
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fanqie.book import parse_book_id  # noqa: E402
from qqbot.commands import parse_range  # noqa: E402
from qqbot.jobs import Job, JobManager  # noqa: E402
from qqbot.settings import Settings  # noqa: E402

PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>查询任务状态</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f3f4f6;color:#111827;
  font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
  display:flex;align-items:center;justify-content:center;min-height:100vh;padding:24px}
.card{background:#fff;border-radius:14px;padding:36px 32px 30px;width:100%;
  max-width:430px;box-shadow:0 6px 28px rgba(17,24,39,.08)}
.ic{width:64px;height:64px;border-radius:50%;margin:0 auto 18px;
  display:flex;align-items:center;justify-content:center;font-size:28px}
.ic.blue{background:#e8f0fe} .ic.green{background:#e7f8ee}
.ic.red{background:#feecec}
h2{margin:0 0 8px;text-align:center;font-size:21px;font-weight:700;letter-spacing:.3px}
.sub{text-align:center;color:#6b7280;font-size:13.5px;margin:0 0 22px}
input{width:100%;padding:12px 14px;border:1px solid #e5e7eb;border-radius:9px;
  font-size:14px;color:#111827;background:#fff;outline:none}
input:focus{border-color:#2f7cf6;box-shadow:0 0 0 3px rgba(47,124,246,.11)}
.btn{width:100%;margin-top:20px;padding:13px;border:0;border-radius:9px;
  background:#2f7cf6;color:#fff;font-size:15px;font-weight:600;cursor:pointer}
.btn:hover{background:#2668d8}
.foot{margin-top:22px;text-align:center;font-size:12.5px;color:#9ca3af}
.foot a{color:#2f7cf6;text-decoration:none;cursor:pointer}
.tip{text-align:center;font-size:12.5px;color:#9ca3af;margin-top:14px}
.bar{height:8px;background:#f1f2f4;border-radius:6px;overflow:hidden;margin:18px 0 10px}
.bar>i{display:block;height:100%;width:0;background:linear-gradient(90deg,#2f7cf6,#22c55e);
  transition:width .35s}
.meta{display:flex;justify-content:space-between;font-size:12.5px;color:#6b7280}
.files{margin-top:18px;display:flex;flex-direction:column;gap:10px}
.files a{display:block;text-align:center;padding:13px;border-radius:9px;background:#22c55e;
  color:#fff;text-decoration:none;font-weight:600;font-size:14.5px}
.files a:hover{background:#1ea34d}
.err{color:#ef4444;font-size:13px;text-align:center;margin-top:10px}
.hidden{display:none}
</style></head><body><div class="card">

<!-- 查询页 -->
<div id="v-query">
  <div class="ic blue">🔍</div>
  <h2>查询任务状态</h2>
  <p class="sub">请输入您的任务 ID 进行查询</p>
  <input id="qid" type="text" placeholder="f7756287-3d84-48c5-b7e9-2de88e3bbc44">
  <button class="btn" id="qgo">立即查询</button>
  <p class="tip">任务 ID 可在提交下载后获得</p>
</div>

<!-- 结果页 -->
<div id="v-result" class="hidden">
  <div class="ic blue" id="ric">⏳</div>
  <h2 id="rtitle">准备中</h2>
  <p class="sub" id="rsub">正在读取任务…</p>
  <div class="bar hidden" id="rbar"><i id="rfill"></i></div>
  <div class="meta hidden" id="rmeta"><span id="rleft"></span><span id="rright"></span></div>
  <div class="files" id="rfiles"></div>
  <p class="err hidden" id="rerr"></p>
  <p class="tip" id="rid"></p>
  <p class="foot"><a id="back">查询其他任务</a></p>
</div>
</div>
<script>
const $=s=>document.querySelector(s);
const params=new URLSearchParams(location.search);
let task=params.get('task')||params.get('id')||'';

function show(v){['query','result'].forEach(k=>$('#v-'+k).classList.add('hidden'));
  $('#v-'+v).classList.remove('hidden')}
$('#qgo').onclick=()=>{
  const v=$('#qid').value.trim(); if(!v){$('#qid').focus();return}
  location.href='/?task='+encodeURIComponent(v);
};
$('#qid').addEventListener('keydown',e=>{if(e.key==='Enter')$('#qgo').click()});
$('#back').onclick=()=>{location.href='/'};
function fmtSize(b){return b>1048576?(b/1048576).toFixed(1)+' MB':(b/1024).toFixed(0)+' KB'}
async function poll(){
  try{
    const r=await fetch('/api/status?task='+encodeURIComponent(task));
    const d=await r.json();
    show('result');
    if(r.status===404){$('#ric').className='ic red';$('#ric').textContent='✕';
      $('#rtitle').textContent='任务不存在';$('#rsub').textContent='请检查任务 ID 是否正确';return}
    if(!r.ok) throw new Error(d.error||('HTTP '+r.status));
    const p=d.total?Math.floor(d.done*100/d.total):(d.status==='done'?100:0);
    if(d.status==='running'||d.status==='queued'){
      $('#ric').className='ic blue';$('#ric').textContent='⏳';
      $('#rtitle').textContent=d.status==='queued'?'排队中':'下载中';
      $('#rsub').textContent=(d.status==='queued'&&d.queue_ahead>0)
        ? `前面还有 ${d.queue_ahead} 个任务，请稍候` : (d.title||d.book_id);
      $('#rbar').classList.remove('hidden');$('#rmeta').classList.remove('hidden');
      $('#rfill').style.width=p+'%';
      $('#rleft').textContent=`${d.done}/${d.total} 章 · 失败 ${d.failed}`;
      $('#rright').textContent=p+'%';
      $('#rfiles').innerHTML='';$('#rerr').classList.add('hidden');
      $('#rid').textContent='任务 ID：'+task;
      setTimeout(poll,1200);return;
    }
    $('#rbar').classList.add('hidden');$('#rmeta').classList.add('hidden');
    if(d.status==='done'){
      $('#ric').className='ic green';$('#ric').textContent='✓';
      $('#rtitle').textContent='下载完成!';$('#rsub').textContent='您的小说已准备就绪';
      $('#rfiles').innerHTML=(d.files||[]).map(f=>
        `<a href="/api/download?task=${encodeURIComponent(task)}&f=${f.idx}">立即下载 ${f.name} · ${fmtSize(f.size)}</a>`
      ).join('')||'';
    }else if(d.status==='cancelled'){
      $('#ric').className='ic red';$('#ric').textContent='✕';
      $('#rtitle').textContent='已取消';$('#rsub').textContent='任务被取消';
    }else{
      $('#ric').className='ic red';$('#ric').textContent='✕';
      $('#rtitle').textContent='下载失败';$('#rsub').textContent='';
      $('#rerr').classList.remove('hidden');$('#rerr').textContent=d.error||'未知错误';
    }
    $('#rid').textContent='任务 ID：'+task;
  }catch(e){
    show('result');$('#ric').className='ic red';$('#ric').textContent='✕';
    $('#rtitle').textContent='查询出错';$('#rsub').textContent='';
    $('#rerr').classList.remove('hidden');$('#rerr').textContent=e.message;
  }
}
if(task){ show('result'); poll(); } else { show('query'); }
</script></body></html>"""


class WebApp:
    def __init__(self, cfg: Settings, jobs: JobManager | None = None) -> None:
        self.cfg = cfg
        # 与机器人共用一个任务队列；独立运行时才自建
        self.jobs = jobs or JobManager(cfg)
        self.out_root = Path(cfg.output_dir or "downloads")

    def job_view(self, job: Job) -> dict:
        result = job.result
        files = []
        if result:
            for idx, p in enumerate(result.files):
                try:
                    files.append({"idx": idx, "name": p.name,
                                  "size": p.stat().st_size})
                except OSError:
                    pass
        return {
            "task": job.token,
            "book_id": job.book_id,
            "title": (result.title if result else job.label),
            "status": job.status,
            "done": job.done,
            "total": job.total,
            "failed": job.failed,
            "elapsed": job.elapsed(),
            "error": job.error,
            "files": files,
            "queue_ahead": sum(1 for j in self.jobs.snapshot()
                               if j.id < job.id
                               and j.status in ("queued", "running")),
        }

    def find(self, task: str, job_id: str = "") -> Job | None:
        if task:
            for j in self.jobs.snapshot():
                if j.token and j.token == task:
                    return j
        if job_id.isdigit():
            return self.jobs.get(int(job_id))
        return None


def make_handler(app: WebApp, password: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "fanqie-web/2.0"

        def log_message(self, *a):
            return

        def _authed(self) -> bool:
            return not password or self.headers.get("X-Pwd", "") == password

        def _json(self, obj, code: int = 200) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _html(self, text: str) -> None:
            body = text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            try:
                return json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception:  # noqa: BLE001
                return {}

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            path = parsed.path

            if path in ("/", "/index.html", "/query"):
                return self._html(PAGE)
            # 查询/下载按任务 UUID 寻址，UUID 不可猜测，GET 不再要求密码

            if path == "/api/status":
                job = app.find((qs.get("task") or [""])[0],
                               (qs.get("id") or [""])[0])
                if not job:
                    return self._json({"error": "任务不存在"}, 404)
                return self._json(app.job_view(job))

            if path == "/api/download":
                job = app.find((qs.get("task") or [""])[0],
                               (qs.get("id") or [""])[0])
                idx = int((qs.get("f") or ["0"])[0])
                if not job or not job.result or idx >= len(job.result.files):
                    return self._json({"error": "文件不存在"}, 404)
                return self._send_file(job.result.files[idx])

            if path == "/api/history":
                items = []
                root = app.out_root
                if root.exists():
                    for p in sorted(
                            (x for x in root.rglob("*") if x.is_file()
                             and x.suffix.lower() in (".txt", ".epub")
                             and x.parent.name != "chapters"),
                            key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
                        items.append({"name": p.name, "title": p.parent.name,
                                      "size": p.stat().st_size,
                                      "path": str(p)})
                return self._json({"items": items})

            self.send_error(404)

        def _send_file(self, p: Path) -> None:
            try:
                data = p.read_bytes()
            except OSError:
                return self._json({"error": "读取失败"}, 500)
            name = urllib.parse.quote(p.name)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition",
                             f"attachment; filename*=UTF-8''{name}")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            if not self._authed():
                return self._json({"error": "密码错误"}, 403)
            if self.path != "/api/start":
                return self.send_error(404)
            body = self._read_json()
            source = str(body.get("source") or "").strip()
            try:
                book_id = parse_book_id(source)
            except ValueError:
                return self._json({"error": "认不出书籍 ID，请贴番茄链接"}, 400)
            start, end, limit = parse_range(str(body.get("range") or "全部"))
            fmts = tuple(f.strip().lower()
                         for f in str(body.get("format") or "txt,epub").split(",")
                         if f.strip())
            job = app.jobs.submit(
                book_id=book_id, label=book_id, requester=0, scope="web",
                target=0, fmts=fmts, start=start, end=end, limit=limit)
            job.token = str(uuid.uuid4())
            return self._json({"task": job.token, "id": job.id})

    return Handler


def serve(cfg: Settings, host: str, port: int, password: str,
          jobs: JobManager | None = None) -> None:
    app = WebApp(cfg, jobs=jobs)
    httpd = ThreadingHTTPServer((host, port), make_handler(app, password))
    print(f"[web] 控制台 http://{host}:{port}", flush=True)
    print(f"[web] 后端 {cfg.backend}  并发 {cfg.jobs}  "
          f"密码 {'已设置' if password else '未设置'}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main() -> int:
    import argparse

    p = argparse.ArgumentParser(prog="fanqie-web")
    p.add_argument("--config", default="/opt/fanqie-bot/qqbot/config.json")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--password", default=os.environ.get("FQ_WEB_PASSWORD", ""))
    args = p.parse_args()
    cfg = Settings.load(args.config)
    serve(cfg, args.host, args.port, args.password)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
