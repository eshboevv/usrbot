#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Userbot + Inline o‘yinlar + FastSaverAPI downloader (UZBEK UI)
- Instagram/TikTok FastSaverAPI: 1080p/60fps afzal, MP4 streamable (telefonlarda muammosiz).
- Shaxmat (python-chess + Stockfish bo‘lsa professional AI; bo‘lmasa kuchli fallback).
- Shashka (rus qoidalari): majburiy maksimal urish, damka uchishi, mid-promotion, kuchli AI.
- AI 5–7 soniya “o‘ylaydi”.
- UI to‘liq o‘zbekcha: Oq/Qora kimligi, navbat kimda — **nik** bilan.
- Inline callback xavfsizligi: safe_answer/safe_edit_inline (“query id invalid”, “not modified” yo‘q).
"""

#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, re, json, shutil, tempfile, asyncio, random, time
from pathlib import Path
from typing import Dict, Tuple, Optional, List
from urllib.parse import urlparse
from collections import deque

# ⬇⬇⬇ DOTENVNI DARHOL YUKLANG (muammo shu edi)
from dotenv import load_dotenv
load_dotenv()

from loguru import logger
from colorama import init as colorama_init
import yt_dlp   

# ---- Chess deps
try:
    import chess
    import chess.engine
    CHESS_OK = True
except Exception:
    chess = None
    CHESS_OK = False

# ---- Telethon
from telethon import TelegramClient, events, Button
from telethon.errors import (
    FloodWaitError,
    MessageTooLongError,
    QueryIdInvalidError,
    PersistentTimestampOutdatedError,
)
from telethon.tl.types import Chat, Channel
from telethon.tl.functions.updates import GetStateRequest

# ---- FastSaverAPI adapter (alohida fayl) — faqat bitta import bloki!
try:
    from fastsaver_client import fs_fetch_best, download_to_temp, FSAPIError, FSNoPoints
except ImportError:
    from fastsaver_client import fs_fetch_best, download_to_temp, FSAPIError
    class FSNoPoints(Exception): pass


# ---------- LOG & ENV ----------
colorama_init(autoreset=True)
logger.remove()
logger.add(lambda m: print(m, end=""),
           format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{message}</cyan>\n",
           level="INFO")

load_dotenv()
API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
SESSION_NAME = os.getenv("SESSION_NAME", "userbot_session")
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
STOCKFISH_PATH = os.getenv("STOCKFISH_PATH", "").strip()

if not API_ID or not API_HASH:
    logger.error("API_ID/API_HASH .env da kerak"); raise SystemExit(1)

# ---------- SETTINGS ----------
SETTINGS_PATH = Path("userbot_settings.json")
class Settings:
    def __init__(self, p: Path):
        self.path = p
        self.groups_enabled = False
        self.allowed_users: List[int] = []
        self.pro_chess = True
        self.pro_shashka = True
        self.load()
    def load(self):
        if self.path.exists():
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                self.groups_enabled = bool(d.get("groups_enabled", False))
                self.allowed_users  = list(map(int, d.get("allowed_users", [])))
                self.pro_chess      = bool(d.get("pro_chess", True))
                self.pro_shashka    = bool(d.get("pro_shashka", True))
            except Exception:
                pass
    def save(self):
        self.path.write_text(json.dumps({
            "groups_enabled": self.groups_enabled,
            "allowed_users":  self.allowed_users,
            "pro_chess":      self.pro_chess,
            "pro_shashka":    self.pro_shashka,
        }, ensure_ascii=False, indent=2), encoding="utf-8")

settings = Settings(SETTINGS_PATH)
OWNER_ID: Optional[int] = None
def is_owner(uid:int)->bool: return OWNER_ID is not None and uid==OWNER_ID
def is_allowed(uid:int)->bool: return is_owner(uid) or (uid in settings.allowed_users)

# ---------- Downloader (yt-dlp fallback) ----------
TIKTOK_RX = re.compile(r"(https?://(?:www\.)?(?:tiktok\.com|vm\.tiktok\.com|vt\.tiktok\.com)[^\s]+)", re.I)
INSTAGRAM_RX = re.compile(r"(https?://(?:www\.)?instagram\.com/[^\s]+)", re.I)
def _ffmpeg_ok()->bool: return shutil.which("ffmpeg") is not None
def _mk_tmpdir()->Path: return Path(tempfile.mkdtemp(prefix="dl_"))
def normalize_url(u:str)->str: return u.strip().rstrip(").,;\"'")
def is_valid_url(url:str)->bool:
    try:
        p = urlparse(url); return p.scheme in ("http","https") and bool(p.netloc)
    except: return False
def detect_links(text:str)->List[str]:
    if not text: return []
    out=[]; out+=TIKTOK_RX.findall(text); out+=INSTAGRAM_RX.findall(text)
    for t in text.split():
        if t.startswith(("http://","https://")): out.append(t.strip())
    fin=[]
    for u in out:
        u2=normalize_url(u)
        if is_valid_url(u2) and u2 not in fin: fin.append(u2)
    return fin

def _base_yt_opts()->dict:
    o={"quiet":True,"no_warnings":True,"noprogress":True,"ignoreerrors":True,"retries":8,
       "fragment_retries":8,"socket_timeout":30,"concurrent_fragment_downloads":3,
       "http_headers":{"User-Agent":"Mozilla/5.0"},
       "geo_bypass":True,
       "format": "bv*+ba/b",
       "format_sort": ["res:1080", "fps", "vcodec:avc1", "acodec:mp4a", "ext:mp4"],
    }
    return o

def _yt_opts(outdir:Path, video=True)->dict:
    b=_base_yt_opts()
    b.update({"outtmpl":str(outdir/"%(title).200B.%(ext)s"),
              "force_overwrites":True,
              "postprocessor_args":["-movflags","+faststart"]})
    if video and _ffmpeg_ok():
        b["postprocessors"] = [{"key":"FFmpegVideoRemuxer","preferedformat":"mp4"}]
    return b

def _collect_files(info,outdir:Path)->List[Path]:
    fs=[]
    def add(d):
        p=d.get("filepath")
        if p and Path(p).is_file(): fs.append(Path(p))
    if not info: return fs
    if isinstance(info.get("entries"), list):
        for e in info["entries"] or []:
            if not e: continue
            if "requested_downloads" in e:
                for d in e["requested_downloads"]: add(d)
            elif "filepath" in e: add(e)
    else:
        if "requested_downloads" in info:
            for d in info["requested_downloads"]: add(d)
        elif "filepath" in info: add(info)
    if not fs: fs=[p for p in outdir.glob("*") if p.is_file()]
    return fs

def download_media_ytdlp(url:str)->Tuple[List[Path],List[str]]:
    logs=[]; out=_mk_tmpdir(); url=normalize_url(url)
    if not _ffmpeg_ok():
        logs.append("⚠️ FFmpeg topilmadi — ba’zi videolarda merge/codec muammosi bo‘lishi mumkin.")
    def hook(d):
        if d.get("status")=="finished": logs.append(f"✔ Yuklandi: {d.get('filename')}")
    files=[]; vid_err=""
    try:
        o=_yt_opts(out,True); o["progress_hooks"]=[hook]
        with yt_dlp.YoutubeDL(o) as y: info=y.extract_info(url, download=True); files=_collect_files(info,out)
    except Exception as e:
        vid_err=str(e); logs.append(f"⚠️ Video rejimi xatolik: {e}")
    need_img=(not files) or ("There is no video in this post" in vid_err)
    if not need_img: return files,logs
    try:
        o=_yt_opts(out,False); o["progress_hooks"]=[hook]
        with yt_dlp.YoutubeDL(o) as y: info=y.extract_info(url, download=True); imgs=_collect_files(info,out)
        imgs=[p for p in imgs if p.suffix.lower() in {".jpg",".jpeg",".png",".webp"} and p.stat().st_size>0]
        if imgs: files=imgs; logs.append(f"🖼 Rasm rejimi: {len(imgs)} fayl.")
        else: logs.append("⚠️ Rasm rejimi ham media qaytarmadi.")
    except Exception as e2:
        logs.append(f"⚠️ Rasm rejimida xato: {e2}")
    files=[f for f in files if f.exists()]
    return files, logs

# ---------- Clients ----------
client = TelegramClient(SESSION_NAME, API_ID, API_HASH)
bot: Optional[TelegramClient] = None
if BOT_TOKEN:
    bot = TelegramClient("inline_game_bot", API_ID, API_HASH)
else:
    logger.warning("🤖 BOT_TOKEN yo‘q — inline o‘yinlar o‘chirilgan")

BOT_USERNAME = None

# ---------- PTS fix ----------
async def _fix_pts(cli: TelegramClient):
    try:
        await cli(GetStateRequest())
    except PersistentTimestampOutdatedError:
        reset = getattr(cli, "_updates_reset", None)
        if callable(reset):
            await reset()
            await cli(GetStateRequest())

# ---------- Helper: group policy ----------
async def is_group_like(event)->bool:
    chat=await event.get_chat()
    if isinstance(chat, Chat): return True
    if isinstance(chat, Channel) and bool(getattr(chat,"megagroup",False)): return True
    return False
async def should_process_event(event)->bool:
    if event.is_private: return True
    if await is_group_like(event): return settings.groups_enabled
    return False

# ---------- Menyu / Admin ----------
def inline_hint_lines():
    if bot and BOT_USERNAME:
        return (f"• `.chess`  → `@{BOT_USERNAME} chess @user [w|b|r]`\n"
                f"• `.shashka` → `@{BOT_USERNAME} shashka @user [w|b|r]`")
    elif bot:
        return "• Inline o‘yinlar: `@<bot_username> chess ...` yoki `@<bot_username> shashka ...`"
    else:
        return "• Inline o‘yinlar hozir o‘chirilgan (BOT_TOKEN yo‘q)"

@client.on(events.NewMessage(pattern=r"^\.menu$"))
async def menu_cmd(ev):
    s=await ev.get_sender()
    if not is_allowed(s.id): return
    status="ON ✅" if settings.groups_enabled else "OFF ❌"
    pro = f"AI: Shaxmat={'ON' if settings.pro_chess else 'OFF'}, Shashka={'ON' if settings.pro_shashka else 'OFF'}"
    txt=("**Menyu**\n"
         "• `.status`\n"
         "• `.group_on` / `.group_off`\n"
         "• `.allow @user|id` / `.deny @user|id` / `.allow_list`\n"
         "• `.pro on|off` | `.pro chess on|off` | `.pro shashka on|off` | `.pro status`\n"
         f"{inline_hint_lines()}\n"
         f"📦 Guruh rejimi: **{status}**\n"
         f"🤖 {pro}\n"
         f"🎬 FastSaverAPI → 1080p (60fps afzal), MP4 faststart\n"
         "ℹ️ Link kelganda: **QIDIRILMOQDA ...** xabari ko‘rsatiladi.")
    await ev.reply(txt, parse_mode="markdown")

@client.on(events.NewMessage(pattern=r"^\.group_on$"))
async def group_on(ev):
    s=await ev.get_sender()
    if not is_owner(s.id): return
    settings.groups_enabled=True; settings.save()
    await ev.reply("✅ Guruhlarda ishlash YOQILDI.")

@client.on(events.NewMessage(pattern=r"^\.group_off$"))
async def group_off(ev):
    s=await ev.get_sender()
    if not is_owner(s.id): return
    settings.groups_enabled=False; settings.save()
    await ev.reply("🛑 Guruhlarda ishlash O‘CHIRILDI.")

@client.on(events.NewMessage(pattern=r"^\.status$"))
async def status_cmd(ev):
    s=await ev.get_sender()
    if not is_allowed(s.id): return
    me=await client.get_me()
    await ev.reply(
        f"**Userbot**: @{me.username or me.id}\n"
        f"FFmpeg: {'OK' if _ffmpeg_ok() else 'NOT FOUND'}\n"
        f"Guruh rejimi: {'ON' if settings.groups_enabled else 'OFF'}\n"
        f"Inline bot: {'ON' if bot else 'OFF'}{(' (@'+BOT_USERNAME+')') if (bot and BOT_USERNAME) else ''}\n"
        f"python-chess: {'OK' if CHESS_OK else 'NOT INSTALLED'}\n"
        f"Stockfish: {'configured' if (STOCKFISH_PATH or shutil.which('stockfish')) else 'not found'}\n"
        f"AI → Shaxmat={'ON' if settings.pro_chess else 'OFF'}, Shashka={'ON' if settings.pro_shashka else 'OFF'}",
        parse_mode="markdown"
    )

@client.on(events.NewMessage(pattern=r"^\.pro(?:\s+(.+))?$"))
async def pro_cmd(ev):
    s=await ev.get_sender()
    if not is_owner(s.id): return
    arg=(ev.pattern_match.group(1) or "").strip().lower()
    if arg in ("status",""):
        await ev.reply(f"AI holati: Shaxmat={'ON' if settings.pro_chess else 'OFF'}, Shashka={'ON' if settings.pro_shashka else 'OFF'}")
        return
    if arg in ("on","off"):
        v = arg=="on"
        settings.pro_chess=v; settings.pro_shashka=v; settings.save()
        await ev.reply(f"AI barcha o‘yinlar uchun {'YOQILDI' if v else 'O‘CHIRILDI'}."); return
    if arg.startswith("chess"):
        if (" on" not in arg) and (" off" not in arg): await ev.reply("`.pro chess on|off`"); return
        v = " on" in arg or arg.endswith(" on")
        settings.pro_chess=v; settings.save(); await ev.reply(f"AI (Shaxmat) {'ON' if v else 'OFF'}."); return
    if arg.startswith("shashka"):
        if (" on" not in arg) and (" off" not in arg): await ev.reply("`.pro shashka on|off`"); return
        v = " on" in arg or arg.endswith(" on")
        settings.pro_shashka=v; settings.save(); await ev.reply(f"AI (Shashka) {'ON' if v else 'OFF'}."); return
    await ev.reply("Foyd.: `.pro on|off` | `.pro chess on|off` | `.pro shashka on|off` | `.pro status`")

async def _res_uid(arg: str, ev)->Optional[int]:
    arg=(arg or "").strip()
    if ev.is_reply and not arg:
        r=await ev.get_reply_message(); return (await r.get_sender()).id
    if not arg: return None
    if arg.startswith("@") or not arg.isdigit():
        try: ent=await client.get_entity(arg); return ent.id
        except: return None
    try: return int(arg)
    except: return None

@client.on(events.NewMessage(pattern=r"^\.allow(?:\s+(.+))?$"))
async def allow_cmd(ev):
    s=await ev.get_sender()
    if not is_owner(s.id): return
    uid=await _res_uid(ev.pattern_match.group(1), ev)
    if not uid: await ev.reply("`.allow @user|id` yoki reply"); return
    if uid in settings.allowed_users: await ev.reply("Allaqachon ruxsat bor."); return
    settings.allowed_users.append(uid); settings.save()
    await ev.reply(f"✅ Ruxsat berildi: {uid}")

@client.on(events.NewMessage(pattern=r"^\.deny(?:\s+(.+))?$"))
async def deny_cmd(ev):
    s=await ev.get_sender()
    if not is_owner(s.id): return
    uid=await _res_uid(ev.pattern_match.group(1), ev)
    if not uid: await ev.reply("`.deny @user|id` yoki reply"); return
    if uid in settings.allowed_users:
        settings.allowed_users.remove(uid); settings.save(); await ev.reply(f"🗑 Olib tashlandi: {uid}")
    else: await ev.reply("Ro‘yxatda yo‘q.")

@client.on(events.NewMessage(pattern=r"^\.allow_list$"))
async def allow_list_cmd(ev):
    s=await ev.get_sender()
    if not is_owner(s.id): return
    if not settings.allowed_users: await ev.reply("Ro‘yxat bo‘sh."); return
    await ev.reply("✅ Ruxsat berilganlar:\n"+"\n".join(f"- {i}" for i in settings.allowed_users))

@client.on(events.NewMessage(pattern=r"^\.chess$"))
async def chess_hint_cmd(ev):
    s=await ev.get_sender()
    if not is_allowed(s.id): return
    if not bot: await ev.reply("🤖 BOT_TOKEN yo‘q. Inline o‘yin uchun bot kerak."); return
    await ev.reply(f"`@{BOT_USERNAME or 'bot_username'} chess @user [w|b|r]`", parse_mode="markdown")

@client.on(events.NewMessage(pattern=r"^\.checkers$|^\.shashka$"))
async def shashka_hint_cmd(ev):
    s=await ev.get_sender()
    if not is_allowed(s.id): return
    if not bot: await ev.reply("🤖 BOT_TOKEN yo‘q. Inline o‘yin uchun bot kerak."); return
    await ev.reply(f"`@{BOT_USERNAME or 'bot_username'} shashka @user [w|b|r]`", parse_mode="markdown")

# ---------- URL → download & reply ----------
async def process_url_and_reply(ev, url: str):
    try:
        if not is_valid_url(url):
            return

        who = "YOU" if ev.is_private and ev.out else ("IN" if ev.is_private else "GROUP/CHANNEL")
        logger.info(f"[{who}] URL aniqlandi → {url}")

        msg = None
        try:
            msg = await ev.reply("**QIDIRILMOQDA ...** 🔎", parse_mode="markdown")
        except:
            pass

        low = url.lower()
        sent_any = False

        # 1) FastSaverAPI (Instagram/TikTok) — 1080p/60fps afzal + 403 refresh
        if ("instagram.com" in low) or ("tiktok.com" in low) or ("vm.tiktok.com" in low) or ("vt.tiktok.com" in low) or ("threads.net" in low):
            try:
                data = await fs_fetch_best(url)
                direct = data["direct_url"]
                headers = data.get("download_headers") or {}
                suffix = ".mp4" if direct.lower().endswith(".mp4") else ".mp4"

                tried_refresh = False
                while True:
                    try:
                        tmp = await download_to_temp(direct, suffix=suffix, headers=headers)
                        break
                    except FSAPIError as e:
                        s = (str(e) or "").lower()
                        if (getattr(e, "status", None) == 403 or "signature mismatch" in s) and not tried_refresh:
                            logger.warning("FastSaver direct URL eskirgan, yangilanmoqda…")
                            data = await fs_fetch_best(url)  # refresh signed url
                            direct = data["direct_url"]
                            headers = data.get("download_headers") or {}
                            tried_refresh = True
                            continue
                        else:
                            raise  # boshqa xato — fallback’ga tushamiz

                cap = f"🎬 Video (FastSaverAPI, via {data.get('via','?')}, base={data.get('base_used','?')})"
                await ev.reply(file=tmp, supports_streaming=True, caption=cap)
                try:
                    os.remove(tmp)
                except:
                    pass
                sent_any = True

            except FSNoPoints as e:
                logger.error(f"FastSaverAPI ball tugagan: {e} → yt-dlp fallback")
            except FSAPIError as e:
                logger.error(f"FastSaverAPI xato: {e} → yt-dlp fallback")
            except Exception as e:
                logger.exception(f"FastSaverAPI kutilmagan xato: {e} → yt-dlp fallback")

        # 2) Fallback: yt-dlp (FastSaver muvaffaqiyatsiz bo‘lsa yoki IG/TT emas)
        if not sent_any:
            loop = asyncio.get_running_loop()
            files, logs = await loop.run_in_executor(None, download_media_ytdlp, url)
            for l in logs:
                logger.info(l)

            if not files:
                if msg:
                    try:
                        await msg.edit("❌ Yuklab bo‘lmadi.")
                    except:
                        pass
                else:
                    await ev.reply("❌ Yuklab bo‘lmadi.")
                return

            for i in range(0, len(files), 10):
                batch = files[i:i+10]
                try:
                    if len(batch) == 1:
                        await ev.reply(file=str(batch[0]), supports_streaming=True)
                    else:
                        await ev.reply(file=[str(p) for p in batch])
                except FloodWaitError as fw:
                    await asyncio.sleep(fw.seconds + 2)
                    await ev.reply(file=[str(p) for p in batch])
                except MessageTooLongError:
                    await ev.reply("ℹ️ Juda ko‘p/kattakon fayl. Birma-bir yuboraman…")
                    for p in batch:
                        await ev.reply(file=str(p))

            # vaqtinchalik papkani tozalashga urinamiz
            try:
                root = files[0].parent if files else None
                if root and root.exists():
                    shutil.rmtree(root, ignore_errors=True)
            except:
                pass

        if msg:
            try:
                await msg.edit("✅ Tayyor")
            except:
                pass

    except Exception as e:
        logger.error(f"process_url xato: {e}")

# ---------- message listeners ----------
@client.on(events.NewMessage(incoming=True))
async def on_in(ev: events.NewMessage.Event):
    try:
        if not await should_process_event(ev): return
        urls=detect_links(ev.message.message or "")
        for u in urls: await process_url_and_reply(ev,u)
    except Exception as e:
        logger.error(f"incoming handler: {e}")

@client.on(events.NewMessage(outgoing=True))
async def on_out(ev: events.NewMessage.Event):
    try:
        t=ev.message.message or ""
        if t.startswith("."): return
        if not await should_process_event(ev): return
        urls=detect_links(t)
        for u in urls: await process_url_and_reply(ev,u)
    except Exception as e:
        logger.error(f"outgoing handler: {e}")

# ---------- SAFE EDIT & ANSWER ----------
def _event_key(e: events.CallbackQuery.Event):
    if getattr(e, "inline_message_id", None):
        return ("inline", e.inline_message_id)
    return ("chat", e.chat_id, e.message_id)

CH_SIG: Dict[Tuple, Tuple[str,str]] = {}
CK_SIG: Dict[Tuple, Tuple[str,str]] = {}

def _btn_signature(buttons)->str:
    rows=[]
    for row in buttons:
        r=[]
        for b in row:
            lab = getattr(b, 'text', None) or getattr(b, 'label', '')
            data = getattr(b, 'data', b)
            if isinstance(data, bytes): data=data.hex()
            r.append({"t":str(lab), "d":str(data)})
        rows.append(r)
    return json.dumps(rows, ensure_ascii=False, separators=(",",":"))

async def safe_edit_inline(e: events.CallbackQuery.Event, text: str, buttons, parse_mode="markdown", game="ch"):
    key=_event_key(e)
    sig_btn=_btn_signature(buttons)
    sig_txt=text.strip()
    cache = CH_SIG if game=="ch" else CK_SIG
    last = cache.get(key)
    if last and last==(sig_txt, sig_btn):
        return
    try:
        await e.edit(text, buttons=buttons, parse_mode=parse_mode)
        cache[key]=(sig_txt, sig_btn)
    except Exception as ex:
        if "not modified" in str(ex).lower():
            cache[key]=(sig_txt, sig_btn); return
        logger.error(f"safe_edit_inline error: {ex}")

_ANSWERED_QIDS = set()
_ANSWERED_QIDS_Q = deque(maxlen=1024)
async def safe_answer(e: events.CallbackQuery.Event, text: str = "", alert: bool = False):
    try:
        qid = getattr(e, "query_id", None)
        if qid and qid in _ANSWERED_QIDS:
            return
        await e.answer(text, alert=alert)  # darhol ACK
        if qid:
            _ANSWERED_QIDS.add(qid)
            _ANSWERED_QIDS_Q.append(qid)
            if len(_ANSWERED_QIDS_Q) == _ANSWERED_QIDS_Q.maxlen:
                old = _ANSWERED_QIDS_Q.popleft()
                _ANSWERED_QIDS.discard(old)
    except QueryIdInvalidError:
        pass
    except Exception as ex:
        logger.debug(f"safe_answer: {ex}")

# ---------- NAME HELPER ----------
async def id_to_nick(botcli: TelegramClient, uid: int) -> str:
    try:
        ent = await botcli.get_entity(uid)
        if getattr(ent, "username", None):
            return f"@{ent.username}"
        if getattr(ent, "first_name", None):
            return ent.first_name
    except:
        pass
    return str(uid)

# ---------- CHESS ----------
PIECES = {"r":"♜","n":"♞","b":"♝","q":"♛","k":"♚","p":"♟",
          "R":"♖","N":"♘","B":"♗","Q":"♕","K":"♔","P":"♙"}
CH_GAMES: Dict[Tuple, dict] = {}
STOCKFISH: Optional[chess.engine.SimpleEngine] = None
USE_STOCKFISH=False
AI_DELAY_RANGE=(5.0,7.0)

def ch_render_text(st)->str:
    b=st["board"]
    oq = st["white_name"]
    q = st["black_name"]
    navbat = "Oq" if b.turn==chess.WHITE else "Qora"
    t=(f"**Shaxmat**\n"
       f"Oq: `{oq}`\n"
       f"Qora: `{q}`\n"
       f"Navbat: **{navbat}**")
    if b.is_check(): t+="\n`Shax!`"
    return t

def ch_build_kb(st, select:Optional[int]=None, targets:List[int]=None):
    b: chess.Board = st["board"]; targets=targets or []
    rows=[]
    for r in range(7,-1,-1):
        line=[]
        for f in range(8):
            sq=chess.square(f,r); pc=b.piece_at(sq)
            label="·"
            if pc: label=PIECES[pc.symbol()]
            if sq==select: label="▪"
            elif sq in targets: label="●"
            line.append(Button.inline(label, f"ch:sel:{sq}".encode()))
        rows.append(line)
    ctr=[Button.inline("🏳 Taslim bo‘lish", b"ch:res")]
    if select is not None: ctr.append(Button.inline("❌ Bekor qilish", b"ch:cancel"))
    return rows+[ctr]

# ---- fallback engine (kuchli) ----
import random as _rndm
_rnd = _rndm.Random(42)
ZP=[[ _rnd.getrandbits(64) for _ in range(12)] for __ in range(64)]
ZT = _rnd.getrandbits(64)
def _pz(pi: chess.Piece)->int:
    order={chess.PAWN:0, chess.KNIGHT:1, chess.BISHOP:2, chess.ROOK:3, chess.QUEEN:4, chess.KING:5}
    return order[pi.piece_type] + (0 if pi.color==chess.WHITE else 6)
def ch_hash(b: "chess.Board")->int:
    h=0
    for sq in chess.SQUARES:
        p=b.piece_at(sq)
        if p: h ^= ZP[sq][_pz(p)]
    if b.turn==chess.BLACK: h^=ZT
    return h
class TTEntry:
    __slots__=("depth","score","flag","move")
    def __init__(self, depth, score, flag, move):
        self.depth=depth; self.score=score; self.flag=flag; self.move=move
TT: Dict[int, TTEntry]={}
KILLERS={}; HIST={}
VALS={chess.PAWN:100,chess.KNIGHT:320,chess.BISHOP:335,chess.ROOK:520,chess.QUEEN:1000,chess.KING:0}
MVV=[0,100,320,335,520,1000, 0,100,320,335,520,1000]
def ch_eval(b:"chess.Board")->int:
    s=0
    for p,t in VALS.items():
        s+=len(b.pieces(p, chess.WHITE))*t
        s-=len(b.pieces(p, chess.BLACK))*t
    s += (min(60,b.legal_moves.count()))*(1 if b.turn==chess.WHITE else -1)
    if b.is_check(): s += (-40 if b.turn==chess.WHITE else 40)
    return s
def _cap_score(b, m: "chess.Move")->int:
    vic=b.piece_at(m.to_square); att=b.piece_at(m.from_square)
    v = ((MVV[_pz(vic)] if vic else 0) - (VALS.get(att.piece_type,0)//16 if att else 0))
    if b.is_check(): v+=3
    return v
def order_moves(b, moves, ply, tt_best=None):
    lst=[]
    for m in moves:
        sc=0
        if tt_best and m==tt_best: sc+=50_000
        if b.is_capture(m): sc+=10_000+_cap_score(b,m)
        sc += 5_000 if m in KILLERS.get(ply,[]) else 0
        sc += HIST.get(m.uci(),0)
        lst.append(( -sc, m))
    lst.sort(key=lambda x:x[0])
    return [m for _,m in lst]
def quiescence(b, alpha, beta):
    stand=ch_eval(b)
    if stand>=beta: return beta
    if alpha<stand: alpha=stand
    for m in b.legal_moves:
        if not b.is_capture(m): continue
        b.push(m)
        score=-quiescence(b,-beta,-alpha)
        b.pop()
        if score>=beta: return beta
        if score>alpha: alpha=score
    return alpha
def search(b, depth, alpha, beta, ply, start_t, tlim, prev_best=None):
    h=ch_hash(b); tt=TT.get(h)
    if tt and tt.depth>=depth:
        if tt.flag==0: return tt.score, tt.move, False
        elif tt.flag==1 and tt.score<=alpha: return alpha, tt.move, False
        elif tt.flag==2 and tt.score>=beta:  return beta, tt.move, False
    in_check=b.is_check()
    if depth<=0:
        return quiescence(b, alpha, beta), None, False
    if depth>=3 and not in_check:
        b.push(chess.Move.null())
        sc,_ ,to = search(b, depth-1-2, -beta, -beta+1, ply+1, start_t, tlim, None)
        b.pop()
        sc=-sc
        if to: return 0,None,True
        if sc>=beta: return beta, None, False
    tt_best = tt.move if tt and tt.move in b.legal_moves else prev_best if prev_best in b.legal_moves else None
    moves = order_moves(b, list(b.legal_moves), ply, tt_best)
    best=None
    for i,m in enumerate(moves,1):
        if (time.time()-start_t)>tlim: return 0,None,True
        b.push(m)
        ext = 1 if b.is_check() else 0
        new_depth = depth-1+ext
        reduce = 1 if (i>3 and depth>=3 and not b.is_capture(m)) else 0
        sc,_,to = search(b, new_depth-reduce, -beta, -alpha, ply+1, start_t, tlim, None)
        sc=-sc
        b.pop()
        if to: return 0,None,True
        if sc>=beta:
            ks=KILLERS.get(ply,[]); 
            if m not in ks: KILLERS[ply]=[m]+ks[:1]
            TT[h]=TTEntry(depth, beta, 2, m); return beta, m, False
        if sc>alpha:
            alpha=sc; best=m
            HIST[m.uci()] = HIST.get(m.uci(),0)+depth*depth
    flag=0 if best else 1
    TT[h]=TTEntry(depth, alpha, flag, best)
    return alpha, best, False

def ch_ai_best_move_sync(b: "chess.Board")->Optional["chess.Move"]:
    start=time.time(); best=None; guess=0; tlim=3.8
    for d in range(4, 14):
        alpha=guess-60; beta=guess+60
        for _ in range(3):
            sc, mv, to = search(b, d, alpha, beta, 0, start, tlim, best)
            if to: break
            if sc<=alpha: alpha -= 120; continue
            if sc>=beta:  beta  += 120; continue
            break
        if mv: best=mv; guess=sc
        if (time.time()-start)>tlim*0.9: break
    return best

async def chess_ai_maybe_move(e: events.CallbackQuery.Event):
    try:
        key=_event_key(e); st=CH_GAMES.get(key)
        if not st or st.get("phase")!="play": return
        if not settings.pro_chess: return
        b:chess.Board=st["board"]
        my_uid = st["white"] if b.turn==chess.WHITE else st["black"]
        if my_uid != OWNER_ID: return

        t_start=time.time()
        mv=None
        if USE_STOCKFISH and STOCKFISH:
            loop=asyncio.get_running_loop()
            def _sf():
                return STOCKFISH.play(b, chess.engine.Limit(time=3.5)).move
            mv = await loop.run_in_executor(None, _sf)
        else:
            loop=asyncio.get_running_loop()
            mv = await loop.run_in_executor(None, lambda: ch_ai_best_move_sync(b.copy()))
        spent=time.time()-t_start
        target_delay=random.uniform(*AI_DELAY_RANGE)
        if spent<target_delay:
            await asyncio.sleep(target_delay-spent)

        if not mv: return
        b.push(mv)
        if b.is_checkmate():
            winner = st["white_name"] if b.turn==chess.BLACK else st["black_name"]
            await safe_edit_inline(e, f"**Shax-mat!**\nG‘olib: `{winner}`", [], game="ch"); CH_GAMES.pop(key,None); return
        if b.is_stalemate() or b.can_claim_fifty_moves():
            await safe_edit_inline(e, "**Durrang.**", [], game="ch"); CH_GAMES.pop(key,None); return
        await safe_edit_inline(e, ch_render_text(st), ch_build_kb(st), game="ch")
    except Exception as ex:
        logger.error(f"chess_ai_maybe_move: {ex}")

# ---------- SHASHKA (rus) ----------
def ck_initial()->List[List[Optional[str]]]:
    B=[[None for _ in range(8)] for _ in range(8)]
    for y in range(3):
        for x in range(8):
            if (x+y)%2==1: B[y][x]='b'
    for y in range(5,8):
        for x in range(8):
            if (x+y)%2==1: B[y][x]='w'
    return B
def ck_piece(B,x,y): return B[y][x]
def ck_set(B,x,y,v): B[y][x]=v
def ck_in(x,y): return 0<=x<8 and 0<=y<8
def ck_is_dark(x,y): return (x+y)%2==1
def ck_enemy(p): return 'b' if p.lower()=='w' else 'w'
SYMS={"w":"⚪","W":"⬜","b":"⚫","B":"⬛"}

def ck_render_text(st)->str:
    oq=st["white_name"]; q=st["black_name"]
    navbat = "Oq" if st["turn"]=="w" else "Qora"
    return (f"**Shashka (rus)**\n"
            f"Oq: `{oq}`\n"
            f"Qora: `{q}`\n"
            f"Navbat: **{navbat}**")

def ck_build_kb(st, sel:Tuple[int,int]=None, tgts:List[Tuple[int,int]]=None):
    B=st["board"]; tgts=tgts or []
    rows=[]
    for y in range(7,-1,-1):
        line=[]
        for x in range(8):
            label=" " if not ck_is_dark(x,y) else "."
            p=ck_piece(B,x,y)
            if p: label=SYMS[p]
            if sel and (x,y)==sel: label="▪"
            elif (x,y) in tgts: label="•"
            line.append(Button.inline(label, f"ck:sel:{x},{y}".encode()))
        rows.append(line)
    ctl=[Button.inline("🏳 Taslim bo‘lish", b"ck:res")]
    if sel: ctl.append(Button.inline("❌ Bekor qilish", b"ck:cancel"))
    return rows+[ctl]

def ck_clone(B): return [row[:] for row in B]
def ck_promote(p, ny):
    if p=='w' and ny==0: return 'W'
    if p=='b' and ny==7: return 'B'
    return p

def ck_sequences_for_piece(B, x, y) -> List[dict]:
    p=ck_piece(B,x,y)
    if not p: return []
    enemy=ck_enemy(p)
    seqs=[]
    start=(x,y)
    def dfs(board, cx, cy, piece, path, caps, kings):
        found=False
        if piece in ('W','B'):
            for dx,dy in [(-1,1),(1,1),(-1,-1),(1,-1)]:
                ix,iy=cx+dx,cy+dy
                seen=None
                while ck_in(ix,iy) and ck_is_dark(ix,iy):
                    cur=ck_piece(board,ix,iy)
                    if cur is None:
                        ix+=dx; iy+=dy; continue
                    if cur.lower()==enemy and seen is None:
                        seen=(ix,iy)
                        jx, jy = ix+dx, iy+dy
                        while ck_in(jx,jy) and ck_is_dark(jx,jy) and ck_piece(board,jx,jy) is None:
                            B2=ck_clone(board)
                            ck_set(B2,cx,cy,None)
                            ck_set(B2,ix,iy,None)
                            ck_set(B2,jx,jy,piece)
                            new_kings = kings + (1 if cur.isupper() else 0)
                            dfs(B2, jx, jy, piece, path+[(jx,jy)], caps+[(ix,iy)], new_kings)
                            jx+=dx; jy+=dy
                        break
                    break
        else:
            for dx,dy in [(-1,1),(1,1),(-1,-1),(1,-1)]:
                mx,my = cx+dx, cy+dy
                nx,ny = cx+2*dx, cy+2*dy
                if not (ck_in(nx,ny) and ck_is_dark(nx,ny)): continue
                mid=ck_piece(board,mx,my)
                if not mid or mid.lower()!=enemy: continue
                if ck_piece(board,nx,ny) is not None: continue
                B2=ck_clone(board)
                ck_set(B2,cx,cy,None)
                ck_set(B2,mx,my,None)
                np = ck_promote(piece, ny)
                ck_set(B2,nx,ny,np)
                new_kings = kings + (1 if mid.isupper() else 0)
                dfs(B2, nx, ny, np, path+[(nx,ny)], caps+[(mx,my)], new_kings)
                found=True
        if not found and caps:
            seqs.append({"path":[start]+path, "caps":caps[:], "kings":kings})
    dfs(ck_clone(B), x, y, p, [], [], 0)
    return seqs

def ck_all_legal(B, player)->dict:
    captures=[]
    for y in range(8):
        for x in range(8):
            p=ck_piece(B,x,y)
            if not p: continue
            if (player=='w' and p.lower()!='w') or (player=='b' and p.lower()!='b'): continue
            seqs=ck_sequences_for_piece(B,x,y)
            captures.extend(seqs)
    if captures:
        max_take=max(len(s["caps"]) for s in captures)
        cands=[s for s in captures if len(s["caps"])==max_take]
        if len(cands)>1:
            max_k=max(s["kings"] for s in cands)
            cands=[s for s in cands if s["kings"]==max_k]
        return {"captures":cands, "moves":[]}
    moves=[]
    for y in range(8):
        for x in range(8):
            p=ck_piece(B,x,y)
            if not p: continue
            if (player=='w' and p.lower()!='w') or (player=='b' and p.lower()!='b'): continue
            if p in ('W','B'):
                for dx,dy in [(-1,1),(1,1),(-1,-1),(1,-1)]:
                    ix,iy=x+dx,y+dy
                    while ck_in(ix,iy) and ck_is_dark(ix,iy) and ck_piece(B,ix,iy) is None:
                        moves.append((x,y,ix,iy))
                        ix+=dx; iy+=dy
            else:
                dy = -1 if player=='w' else 1
                for dx in (-1,1):
                    nx,ny=x+dx,y+dy
                    if ck_in(nx,ny) and ck_is_dark(nx,ny) and ck_piece(B,nx,ny) is None:
                        moves.append((x,y,nx,ny))
    return {"captures":[], "moves":moves}

def ck_apply_sequence(B, seq:dict):
    path=seq["path"]
    for i in range(len(path)-1):
        x,y = path[i]
        nx,ny = path[i+1]
        p=ck_piece(B,x,y)
        dx = (nx-x)//max(1,abs(nx-x)) if nx!=x else 0
        dy = (ny-y)//max(1,abs(ny-y)) if ny!=y else 0
        cx,cy = x+dx, y+dy
        while (cx,cy)!=(nx,ny):
            if ck_piece(B,cx,cy) and ck_is_dark(cx,cy):
                ck_set(B,cx,cy,None); break
            cx+=dx; cy+=dy
        ck_set(B,x,y,None)
        p = ck_promote(p, ny)
        ck_set(B,nx,ny,p)

CK_GAMES: Dict[Tuple, dict] = {}

# ---- Shashka AI (kuchli) ----
import random as _rck_rand
_rck = _rck_rand.Random(1337)
ZC=[[[ _rck.getrandbits(64) for _ in range(4)] for __ in range(8)] for ___ in range(8)]
ZCT=_rck.getrandbits(64)
def _pi_idx(p): return {'w':0,'W':1,'b':2,'B':3}[p]
def ck_hash(B, turn):
    h=0
    for y in range(8):
        for x in range(8):
            p=ck_piece(B,x,y)
            if p: h^=ZC[y][x][_pi_idx(p)]
    if turn=='b': h^=ZCT
    return h
class CKTT:
    __slots__=("depth","score","flag","best")
    def __init__(self,d,s,f,b): self.depth=d; self.score=s; self.flag=f; self.best=b
CK_TT: Dict[int,CKTT]={}
def ck_eval(B, turn)->int:
    s=0
    for y in range(8):
        for x in range(8):
            p=ck_piece(B,x,y)
            if not p: continue
            if p=='w': s+=110 + (7-y)*3
            if p=='b': s-=110 + (y)*3
            if p=='W': s+=360
            if p=='B': s-=360
            if 2<=x<=5 and 2<=y<=5: s += 6 if p in ('w','W') else -6
    bl = ck_all_legal(B,'b'); wl = ck_all_legal(B,'w')
    s += 2*len(wl["captures"])+len(wl["moves"])
    s -= 2*len(bl["captures"])+len(bl["moves"])
    s += 4 if turn=='w' else -4
    return s
def ck_order_caps(seqs):
    lst=[]
    for s in seqs:
        sc = 10000*len(s["caps"]) + 300*s["kings"] + len(s["path"])
        lst.append((-sc,s))
    lst.sort(key=lambda x:x[0]); return [s for _,s in lst]
def ck_order_moves(moves):
    lst=[]
    for (x,y,nx,ny) in moves:
        center = (min(abs(3.5-nx),abs(3.5-ny)))
        sc = -center
        lst.append((sc,(x,y,nx,ny)))
    lst.sort(key=lambda x:-x[0]); return [m for _,m in lst]
def ck_search(B, turn, depth, alpha, beta, start_t, tlim):
    if (time.time()-start_t)>tlim: return 0,None,True
    h=ck_hash(B, turn); tt=CK_TT.get(h)
    if tt and tt.depth>=depth:
        if tt.flag==0: return tt.score, tt.best, False
        elif tt.flag==1 and tt.score<=alpha: return alpha, tt.best, False
        elif tt.flag==2 and tt.score>=beta:  return beta, tt.best, False
    legal=ck_all_legal(B, turn)
    caps=legal["captures"]; moves=legal["moves"]
    if depth<=0 or (not caps and not moves):
        return ck_eval(B, turn), None, False
    best=None
    if caps:
        ordered=ck_order_caps(caps)
        for seq in ordered:
            if (time.time()-start_t)>tlim: return 0,None,True
            B2=ck_clone(B); ck_apply_sequence(B2, seq)
            nturn='b' if turn=='w' else 'w'
            sc,_,to = ck_search(B2, nturn, depth-1, -beta, -alpha, start_t, tlim)
            sc=-sc
            if to: return 0,None,True
            if sc>=beta:
                CK_TT[h]=CKTT(depth,beta,2,seq); return beta,seq,False
            if sc>alpha:
                alpha=sc; best=seq
        CK_TT[h]=CKTT(depth,alpha,0 if best else 1,best)
        return alpha,best,False
    else:
        ordered=ck_order_moves(moves)
        for mv in ordered:
            if (time.time()-start_t)>tlim: return 0,None,True
            x,y,nx,ny=mv
            B2=ck_clone(B); p=ck_piece(B,x,y); ck_set(B2,x,y,None); ck_set(B2,nx,ny,ck_promote(p,ny))
            nturn='b' if turn=='w' else 'w'
            sc,_,to = ck_search(B2, nturn, depth-1, -beta, -alpha, start_t, tlim)
            sc=-sc
            if to: return 0,None,True
            if sc>=beta:
                CK_TT[h]=CKTT(depth,beta,2,mv); return beta,mv,False
            if sc>alpha:
                alpha=sc; best=mv
        CK_TT[h]=CKTT(depth,alpha,0 if best else 1,best)
        return alpha,best,False

def ck_ai_best(B, turn):
    start=time.time(); tlim=3.8; best=None; guess=0
    for d in range(8,16):
        a=guess-120; b=guess+120
        for _ in range(3):
            sc, mv, to = ck_search(B, turn, d, a, b, start, tlim)
            if to: break
            if sc<=a: a-=160; continue
            if sc>=b: b+=160; continue
            break
        if mv: best=mv; guess=sc
        if (time.time()-start)>tlim*0.9: break
    return best

async def shashka_ai_maybe_move(e: events.CallbackQuery.Event):
    try:
        key=_event_key(e); st=CK_GAMES.get(key)
        if not st or st.get("phase")!="play": return
        if not settings.pro_shashka: return
        uid_owner = st["white"] if st["turn"]=="w" else st["black"]
        if uid_owner != OWNER_ID: return

        t0=time.time()
        loop=asyncio.get_running_loop()
        mv = await loop.run_in_executor(None, lambda: ck_ai_best(ck_clone(st["board"]), st["turn"]))
        spent=time.time()-t0
        target_delay=random.uniform(*AI_DELAY_RANGE)
        if spent<target_delay:
            await asyncio.sleep(target_delay-spent)

        if not mv:
            winner = st["white_name"] if st["turn"]=="b" else st["black_name"]
            await safe_edit_inline(e, f"**O‘yin tugadi.** G‘olib: `{winner}`", [], game="ck"); CK_GAMES.pop(key,None); return

        B=st["board"]
        if isinstance(mv, dict):  # capture sequence
            ck_apply_sequence(B, mv)
        else:
            x,y,nx,ny=mv
            p=ck_piece(B,x,y); ck_set(B,x,y,None); ck_set(B,nx,ny,ck_promote(p,ny))

        st["turn"] = "b" if st["turn"]=="w" else "w"
        legal=ck_all_legal(B, st["turn"])
        if not legal["captures"] and not legal["moves"]:
            winner = st["white_name"] if st["turn"]=="b" else st["black_name"]
            await safe_edit_inline(e, f"**O‘yin tugadi.** G‘olib: `{winner}`", [], game="ck"); CK_GAMES.pop(key,None); return
        await safe_edit_inline(e, ck_render_text(st), ck_build_kb(st), game="ck")
    except Exception as ex:
        logger.error(f"shashka_ai_maybe_move: {ex}")

# ---------- Inline Query ----------
def _parse_inline(q: str):
    t=(q or "").strip().split()
    if not t: return None,None,None
    game=t[0].lower()
    if game=="checkers": game="shashka"
    if game not in ("chess","shashka"): return None,None,None
    opp=t[1] if len(t)>=2 else None
    col=t[2].lower() if len(t)>=3 else "r"
    if col not in ("w","b","r"): col="r"
    return game, opp, col

async def _resolve_user_id_str(bot_client: TelegramClient, s: str) -> Optional[int]:
    if not s: return None
    if s.startswith("@") or not s.isdigit():
        try: ent=await bot_client.get_entity(s); return ent.id
        except: return None
    try: return int(s)
    except: return None

if bot:
    @bot.on(events.InlineQuery)
    async def on_inline(e: events.InlineQuery.Event):
        host_id=e.sender_id
        if not is_allowed(host_id):
            res=[e.builder.article(
                title="⛔ Ruxsat yo‘q",
                description="Egasi .allow bilan ruxsat berishi kerak",
                text="⛔ Sizga bu botda o‘yin boshlashga ruxsat yo‘q."
            )]; await e.answer(res, cache_time=1); return
        game, opp_str, col = _parse_inline(e.text)
        if not game:
            res=[
                e.builder.article(
                    title="♟ Shaxmat",
                    description="chess @user [w|b|r]",
                    text="`chess @username w` yozib yuboring (w/b/r — oq/qora/random)."),
                e.builder.article(
                    title="⛀ Shashka (rus qoidalari)",
                    description="shashka @user [w|b|r]",
                    text="`shashka @username r` — shashka (random rang)."),
            ]; await e.answer(res, cache_time=1); return
        if not opp_str:
            res=[e.builder.article(
                title="Raqibni kiriting",
                description=f"{game} @user [w|b|r]",
                text=f"`{game} @username [w|b|r]` ko‘rinishida yozing.")]; await e.answer(res, cache_time=1); return
        opp_id = await _resolve_user_id_str(bot, opp_str)
        if not opp_id:
            res=[e.builder.article(
                title="❌ Raqib topilmadi",
                description=f"{opp_str} noto‘g‘ri bo‘lishi mumkin",
                text=f"❌ `{opp_str}` topilmadi. `@username` yoki ID yozing.")]; await e.answer(res, cache_time=1); return
        if opp_id==host_id:
            res=[e.builder.article(
                title="❌ O‘zingiz bilan bo‘lmaydi",
                description="Boshqa foydalanuvchi tanlang",
                text="❌ O‘zingiz bilan o‘yin bo‘lmaydi.")]; await e.answer(res, cache_time=1); return

        host_name = await id_to_nick(bot, host_id)
        opp_name  = await id_to_nick(bot, opp_id)

        if game=="chess":
            if not CHESS_OK:
                res=[e.builder.article(
                    title="♟ Shaxmat (modul kerak)",
                    description="python-chess o‘rnating",
                    text="`pip install python-chess`")]; await e.answer(res, cache_time=1); return
            text=(f"**Shaxmat taklif**\n"
                  f"Mezbon: `{host_name}`\n"
                  f"Raqib: `{opp_name}`\n"
                  f"Rang tanlovi: `{col}`\n\n"
                  f"Raqib, **Qabul qilish** tugmasini bosing.")
            res=[e.builder.article(
                title=f"Shaxmat — {opp_str} ga taklif",
                description="Qabul/Qaytar tugmalari",
                text=text,
                buttons=[[Button.inline("✅ Qabul qilish", f"ch:acc:{host_id}:{opp_id}:{col}".encode()),
                          Button.inline("❌ Rad etish", f"ch:dec:{host_id}:{opp_id}".encode())]]
            )]; await e.answer(res, cache_time=1)
        else:
            text=(f"**Shashka taklif**\n"
                  f"Mezbon: `{host_name}`\n"
                  f"Raqib: `{opp_name}`\n"
                  f"Rang tanlovi: `{col}`\n\n"
                  f"Raqib, **Qabul qilish** tugmasini bosing.")
            res=[e.builder.article(
                title=f"Shashka — {opp_str} ga taklif",
                description="Qabul/Qaytar tugmalari",
                text=text,
                buttons=[[Button.inline("✅ Qabul qilish", f"ck:acc:{host_id}:{opp_id}:{col}".encode()),
                          Button.inline("❌ Rad etish", f"ck:dec:{host_id}:{opp_id}".encode())]]
            )]; await e.answer(res, cache_time=1)

# ---------- Callback ----------
if bot:
    @bot.on(events.CallbackQuery)
    async def on_cb(e: events.CallbackQuery.Event):
        await safe_answer(e)  # darhol ACK
        data=e.data.decode("utf-8","ignore")
        try:
            # CHESS
            if data.startswith("ch:acc:"):
                _,_,host,opp,col = data.split(":")
                if e.sender_id != int(opp): return
                pref = random.choice(["w","b"]) if col=="r" else col
                white = int(host) if pref=="w" else int(opp)
                black = int(opp) if pref=="w" else int(host)
                white_name = await id_to_nick(bot, white)
                black_name = await id_to_nick(bot, black)
                b=chess.Board()
                key=_event_key(e)
                CH_GAMES[key]={"phase":"play","white":white,"black":black,
                               "white_name":white_name,"black_name":black_name,
                               "board":b}
                await safe_edit_inline(e, ch_render_text(CH_GAMES[key]),
                                       ch_build_kb(CH_GAMES[key]), game="ch")
                await chess_ai_maybe_move(e); return
            if data.startswith("ch:dec:"):
                _,_,host,opp=data.split(":")
                if e.sender_id not in (int(opp),int(host)): return
                await safe_edit_inline(e, "**Shaxmat taklif rad etildi.**", [], game="ch")
                CH_GAMES.pop(_event_key(e),None); return
            if data=="ch:res":
                key=_event_key(e); st=CH_GAMES.get(key)
                if not st or st.get("phase")!="play": return
                side = "white" if e.sender_id==st["white"] else ("black" if e.sender_id==st["black"] else None)
                if not side: return
                winner = st["black_name"] if side=="white" else st["white_name"]
                await safe_edit_inline(e, f"🏳 **Taslim.**\nG‘olib: `{winner}`", [], game="ch")
                CH_GAMES.pop(key,None); return
            if data=="ch:cancel":
                key=_event_key(e); st=CH_GAMES.get(key)
                if not st or st.get("phase")!="play": return
                st.pop("sel",None); st.pop("moves",None)
                await safe_edit_inline(e, ch_render_text(st), ch_build_kb(st), game="ch"); return
            if data.startswith("ch:sel:"):
                sq=int(data.split(":")[2]); key=_event_key(e); st=CH_GAMES.get(key)
                if not st or st.get("phase")!="play": return
                b:chess.Board=st["board"]
                my_uid = st["white"] if b.turn==chess.WHITE else st["black"]
                if e.sender_id!=my_uid: return
                pc=b.piece_at(sq)
                if not pc: return
                if (pc.color==chess.WHITE and my_uid!=st["white"]) or (pc.color==chess.BLACK and my_uid!=st["black"]):
                    return
                moves=[m for m in b.legal_moves if m.from_square==sq]
                tgts=[m.to_square for m in moves]
                if st.get("sel") is not None and st.get("sel")!=sq and st.get("moves"):
                    mv = next((m for m in st["moves"] if m.to_square==sq), None)
                    if mv:
                        b.push(mv); st.pop("sel",None); st.pop("moves",None)
                        if b.is_checkmate():
                            winner = st["white_name"] if b.turn==chess.BLACK else st["black_name"]
                            await safe_edit_inline(e, f"**Shax-mat!**\nG‘olib: `{winner}`", [], game="ch")
                            CH_GAMES.pop(key,None); return
                        if b.is_stalemate() or b.can_claim_fifty_moves():
                            await safe_edit_inline(e, "**Durrang.**", [], game="ch"); CH_GAMES.pop(key,None); return
                        await safe_edit_inline(e, ch_render_text(st), ch_build_kb(st), game="ch")
                        await chess_ai_maybe_move(e); return
                st["sel"]=sq; st["moves"]=moves
                await safe_edit_inline(e, ch_render_text(st), ch_build_kb(st, select=sq, targets=tgts), game="ch"); return

            # SHASHKA
            if data.startswith("ck:acc:"):
                _,_,host,opp,col=data.split(":")
                if e.sender_id != int(opp): return
                pref = random.choice(["w","b"]) if col=="r" else col
                white = int(host) if pref=="w" else int(opp)
                black = int(opp) if pref=="w" else int(host)
                white_name = await id_to_nick(bot, white)
                black_name = await id_to_nick(bot, black)
                key=_event_key(e)
                CK_GAMES[key]={"phase":"play","white":white,"black":black,"turn":"w",
                               "white_name":white_name,"black_name":black_name,
                               "board":ck_initial(), "sel":None, "moves":None,
                               "best_map":{}}
                await safe_edit_inline(e, ck_render_text(CK_GAMES[key]),
                                       ck_build_kb(CK_GAMES[key]), game="ck")
                await shashka_ai_maybe_move(e); return
            if data.startswith("ck:dec:"):
                _,_,host,opp=data.split(":")
                if e.sender_id not in (int(opp),int(host)): return
                await safe_edit_inline(e, "**Shashka taklif rad etildi.**", [], game="ck")
                CK_GAMES.pop(_event_key(e),None); return
            if data=="ck:res":
                key=_event_key(e); st=CK_GAMES.get(key)
                if not st or st.get("phase")!="play": return
                side = "white" if e.sender_id==st["white"] else ("black" if e.sender_id==st["black"] else None)
                if not side: return
                winner = st["black_name"] if side=="white" else st["white_name"]
                await safe_edit_inline(e, f"🏳 **Taslim.**\nG‘olib: `{winner}`", [], game="ck")
                CK_GAMES.pop(key,None); return
            if data=="ck:cancel":
                key=_event_key(e); st=CK_GAMES.get(key)
                if not st or st.get("phase")!="play": return
                st["sel"]=None; st["moves"]=None; st["best_map"]={}
                await safe_edit_inline(e, ck_render_text(st), ck_build_kb(st), game="ck"); return
            if data.startswith("ck:sel:"):
                xy=data.split(":")[2]; x,y=map(int,xy.split(","))
                key=_event_key(e); st=CK_GAMES.get(key)
                if not st or st.get("phase")!="play": return
                uid = st["white"] if st["turn"]=="w" else st["black"]

                if st.get("sel") and st.get("moves"):
                    if isinstance(st["moves"][0], dict):
                        seq = st["best_map"].get(st["sel"],{}).get((x,y))
                        if seq:
                            ck_apply_sequence(st["board"], seq)
                            st["sel"]=None; st["moves"]=None; st["best_map"]={}
                            st["turn"] = "b" if st["turn"]=="w" else "w"
                            legal=ck_all_legal(st["board"], st["turn"])
                            if not legal["captures"] and not legal["moves"]:
                                winner = st["white_name"] if st["turn"]=="b" else st["black_name"]
                                await safe_edit_inline(e, f"**O‘yin tugadi.** G‘olib: `{winner}`", [], game="ck"); CK_GAMES.pop(key,None); return
                            await safe_edit_inline(e, ck_render_text(st), ck_build_kb(st), game="ck")
                            await shashka_ai_maybe_move(e); return
                    else:
                        mv = next((m for m in st["moves"] if (m[2],m[3])==(x,y)), None)
                        if mv:
                            B=st["board"]; px,py,nx,ny=mv
                            p=ck_piece(B,px,py); ck_set(B,px,py,None); ck_set(B,nx,ny,ck_promote(p,ny))
                            st["sel"]=None; st["moves"]=None; st["best_map"]={}
                            st["turn"]='b' if st["turn"]=='w' else 'w'
                            legal=ck_all_legal(B, st["turn"])
                            if not legal["captures"] and not legal["moves"]:
                                winner = st["white_name"] if st["turn"]=="b" else st["black_name"]
                                await safe_edit_inline(e, f"**O‘yin tugadi.** G‘olib: `{winner}`", [], game="ck"); CK_GAMES.pop(key,None); return
                            await safe_edit_inline(e, ck_render_text(st), ck_build_kb(st), game="ck")
                            await shashka_ai_maybe_move(e); return

                if e.sender_id!=uid: return
                B=st["board"]; p=ck_piece(B,x,y)
                if not p: return
                if (st["turn"]=="w" and p.lower()!="w") or (st["turn"]=="b" and p.lower()!="b"):
                    return

                legal=ck_all_legal(B, st["turn"])
                if legal["captures"]:
                    options=[s for s in legal["captures"] if s["path"][0]==(x,y)]
                    if not options: return
                    mp={}
                    tgts=set()
                    for s in options:
                        first=s["path"][1]
                        mp.setdefault((x,y),{})[first]=s
                        tgts.add(first)
                    st["sel"]=(x,y); st["moves"]=options; st["best_map"]=mp
                    await safe_edit_inline(e, ck_render_text(st), ck_build_kb(st, sel=(x,y), tgts=list(tgts)), game="ck"); return
                else:
                    moves=[m for m in legal["moves"] if m[0]==x and m[1]==y]
                    if not moves: return
                    tgts=[(m[2],m[3]) for m in moves]
                    st["sel"]=(x,y); st["moves"]=moves; st["best_map"]={}
                    await safe_edit_inline(e, ck_render_text(st), ck_build_kb(st, sel=(x,y), tgts=tgts), game="ck"); return

        except Exception as ex:
            logger.error(f"Callback error: {ex}")
            # e.answer allaqachon safe_answer bilan berilgan

# ---------- Supervisor ----------
async def supervisor():
    global OWNER_ID, BOT_USERNAME, STOCKFISH, USE_STOCKFISH
    await client.start()
    await _fix_pts(client)
    me=await client.get_me(); OWNER_ID=me.id
    logger.success(f"✅ Userbot: @{me.username or me.id} (OWNER_ID={OWNER_ID})")
    if bot:
        await bot.start(bot_token=BOT_TOKEN)
        await _fix_pts(bot)
        meb=await bot.get_me(); BOT_USERNAME=meb.username
        logger.success(f"🤖 Bot: @{BOT_USERNAME} (inline yoqilgan)")
    # Stockfish (professional)
    if CHESS_OK:
        p=STOCKFISH_PATH or shutil.which("stockfish")
        if p:
            try:
                STOCKFISH = chess.engine.SimpleEngine.popen_uci(p)
                USE_STOCKFISH=True
                try:
                    STOCKFISH.configure({"Threads": max(1, (os.cpu_count() or 2)//2), "Hash": 128, "Skill Level": 20, "MultiPV": 1})
                except: pass
                logger.info(f"♟ Stockfish ishga tushdi: {p}")
            except Exception as e:
                logger.warning(f"Stockfish ishga tushmadi: {e}")
        else:
            logger.info("♟ Stockfish topilmadi — kuchli ichki AI ishlatiladi.")
    logger.info(f"Guruh rejimi: {'ON' if settings.groups_enabled else 'OFF'}")
    logger.info("📡 Link kelganda — **QIDIRILMOQDA ...** → media yuboriladi.")
    try:
        if bot:
            await asyncio.gather(client.run_until_disconnected(), bot.run_until_disconnected())
        else:
            await client.run_until_disconnected()
    finally:
        try: await client.disconnect()
        except: pass
        if bot:
            try: await bot.disconnect()
            except: pass
        if CHESS_OK and STOCKFISH:
            try: STOCKFISH.close()
            except: pass

if __name__=="__main__":
    try: asyncio.run(supervisor())
    except (KeyboardInterrupt, SystemExit):
        pass
