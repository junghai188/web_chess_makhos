import asyncio
import os
import random
import sqlite3
import time
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response

app = FastAPI(title="หมากรุก")
game_rooms: dict[str, dict] = {}
werewolf_rooms: dict[str, dict] = {}
WEREWOLF_PHASE_SECONDS = {"night": 30, "day": 30}


@app.get("/game-controls.js")
async def game_controls_script() -> Response:
    return Response(
        content="""
(() => {
  const style = document.createElement("style");
  style.textContent = `
    #game-controls { position:fixed; z-index:20; top:12px; right:12px; display:flex; align-items:center; gap:9px; padding:7px 9px; border:1px solid #ffffff30; border-radius:12px; color:#fff; background:#26352eeF; box-shadow:0 4px 16px #0002; font:500 12px system-ui,sans-serif; }
    #game-countdown { min-width:118px; text-align:center; }
    #game-sound-toggle { min-height:30px; padding:3px 8px; border:1px solid #ffffff40; border-radius:8px; color:inherit; background:#ffffff12; font:inherit; cursor:pointer; }
    #game-countdown[data-urgent="true"] { color:#ffd27a; }
    @media(max-width:520px) { #game-controls { top:8px; right:8px; gap:5px; padding:5px 6px; font-size:11px; } #game-countdown { min-width:92px; } }
  `;
  document.head.append(style);

  const panel = document.createElement("div");
  panel.id = "game-controls";
  panel.setAttribute("role", "group");
  panel.setAttribute("aria-label", "ตัวจับเวลาและเสียงเกม");
  const countdown = document.createElement("span");
  countdown.id = "game-countdown";
  countdown.textContent = "⏱ รอเริ่มเกม";
  countdown.setAttribute("aria-live", "polite");
  const soundButton = document.createElement("button");
  soundButton.id = "game-sound-toggle";
  soundButton.type = "button";
  panel.append(countdown, soundButton);
  document.body.append(panel);

  let audio = null;
  let enabled = localStorage.getItem("gameSoundEnabled") === "true";
  let current = null;
  let lastBeepAt = null;
  let expired = false;

  function updateSoundButton() {
    soundButton.textContent = enabled ? "🔊 เสียงเปิด" : "🔇 เสียงปิด";
    soundButton.setAttribute("aria-pressed", String(enabled));
  }

  function playSound(kind) {
    if (!enabled) return;
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      if (audio.state === "suspended") audio.resume();
      const notes = kind === "phase" ? [523, 659] : kind === "timeout" ? [220, 165] : kind === "tick" ? [880] : [660];
      notes.forEach((frequency, index) => {
        const oscillator = audio.createOscillator();
        const gain = audio.createGain();
        const start = audio.currentTime + index * 0.11;
        oscillator.type = "sine";
        oscillator.frequency.value = frequency;
        gain.gain.setValueAtTime(0.0001, start);
        gain.gain.exponentialRampToValueAtTime(0.12, start + 0.015);
        gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.16);
        oscillator.connect(gain);
        gain.connect(audio.destination);
        oscillator.start(start);
        oscillator.stop(start + 0.17);
      });
    } catch (error) {
      console.warn("เล่นเสียงเกมไม่ได้", error);
    }
  }

  soundButton.addEventListener("click", () => {
    enabled = !enabled;
    localStorage.setItem("gameSoundEnabled", String(enabled));
    updateSoundButton();
    if (enabled) playSound("tick");
  });
  updateSoundButton();

  function setTimer(key, label, deadline) {
    if (!key || !deadline) {
      current = null;
      countdown.textContent = "⏱ รอเริ่มเกม";
      countdown.removeAttribute("data-urgent");
      lastBeepAt = null;
      expired = false;
      return;
    }
    if (!current || current.key !== key) {
      if (current) playSound("phase");
      current = { key, label, deadline };
      lastBeepAt = null;
      expired = false;
    } else {
      current.label = label;
      current.deadline = deadline;
    }
    updateTimer();
  }

  function setTurn(key, label, active = true) {
    if (!active) {
      setTimer(null, "", null);
      return;
    }
    if (!current || current.key !== key) {
      setTimer(key, label, Date.now() + 30000);
    } else {
      current.label = label;
      updateTimer();
    }
  }

  function setDeadline(deadline, key, label) {
    if (!deadline || !key) {
      setTimer(null, "", null);
      return;
    }
    setTimer(key, label, deadline * 1000);
  }

  function updateTimer() {
    if (!current) return;
    const remaining = Math.max(0, Math.ceil((current.deadline - Date.now()) / 1000));
    const minutes = String(Math.floor(remaining / 60)).padStart(2, "0");
    const seconds = String(remaining % 60).padStart(2, "0");
    countdown.textContent = remaining ? `⏱ ${minutes}:${seconds} · ${current.label}` : `⏱ หมดเวลา · ${current.label}`;
    countdown.dataset.urgent = String(remaining > 0 && remaining <= 10);
    if (remaining > 0 && remaining <= 10 && remaining !== lastBeepAt) {
      lastBeepAt = remaining;
      playSound("tick");
    }
    if (!remaining && !expired) {
      expired = true;
      playSound("timeout");
    }
  }

  window.gameControls = { setTurn, setDeadline, playSound };
  window.setInterval(updateTimer, 250);
})();
""",
        media_type="application/javascript",
    )


def werewolf_snapshot(room: dict, seat: int) -> dict:
    player = room["players"][seat]
    return {
        "type": "state",
        "seat": seat,
        "room": room["code"],
        "phase": room["phase"],
        "deadline": room.get("deadline"),
        "day": room["day"],
        "host": room["host"],
        "players": [
            {
                "seat": index,
                "name": item["name"],
                "alive": item["alive"],
                "connected": item["socket"] is not None or item.get("is_ai", False),
                "is_ai": item.get("is_ai", False),
            }
            for index, item in enumerate(room["players"])
        ],
        "role": player["role"],
        "private_note": player["private_note"],
        "wolf_teammates": [
            index for index, item in enumerate(room["players"])
            if player["role"] == "wolf" and item["role"] == "wolf" and index != seat
        ],
        "message": room["message"],
        "winner": room["winner"],
        "submitted": seat in room["actions"] if room["phase"] == "night" else seat in room["votes"],
    }


async def send_werewolf_state(room: dict) -> None:
    for seat, player in enumerate(room["players"]):
        socket = player["socket"]
        if socket is not None:
            await socket.send_json(werewolf_snapshot(room, seat))


async def start_werewolf_timer(room: dict) -> None:
    previous = room.get("timer_task")
    if previous and previous is not asyncio.current_task() and not previous.done():
        previous.cancel()
    seconds = WEREWOLF_PHASE_SECONDS.get(room["phase"])
    if seconds is None:
        room["deadline"] = None
        room["timer_task"] = None
        return
    deadline = time.time() + seconds
    room["deadline"] = deadline
    room["timer_task"] = asyncio.create_task(werewolf_phase_timeout(room, room["phase"], deadline))


async def werewolf_phase_timeout(room: dict, phase: str, deadline: float) -> None:
    try:
        await asyncio.sleep(max(0, deadline - time.time()))
        if room["phase"] != phase or room.get("deadline") != deadline:
            return
        room["timer_task"] = None
        if phase == "night":
            living = [index for index, player in enumerate(room["players"]) if player["alive"]]
            for seat, player in enumerate(room["players"]):
                if (
                    player["alive"] and player["socket"] is not None
                    and player["role"] in {"wolf", "seer", "doctor"}
                    and seat not in room["actions"]
                ):
                    targets = [
                        target for target in living
                        if target != seat and not (
                            player["role"] == "wolf"
                            and room["players"][target]["role"] == "wolf"
                        )
                    ]
                    if targets:
                        room["actions"][seat] = random.choice(targets)
            await resolve_werewolf_night(room)
        elif phase == "day":
            living = [index for index, player in enumerate(room["players"]) if player["alive"]]
            for seat, player in enumerate(room["players"]):
                if player["alive"] and player["socket"] is not None and seat not in room["votes"]:
                    targets = [target for target in living if target != seat]
                    if targets:
                        room["votes"][seat] = random.choice(targets)
            await resolve_werewolf_vote(room)
    except asyncio.CancelledError:
        pass


def werewolf_winner(room: dict) -> str | None:
    living = [player for player in room["players"] if player["alive"]]
    wolves = sum(player["role"] == "wolf" for player in living)
    if wolves == 0:
        return "villagers"
    if wolves >= len(living) - wolves:
        return "werewolves"
    return None


async def resolve_werewolf_night(room: dict) -> None:
    actors = [
        seat for seat, player in enumerate(room["players"])
        if player["alive"] and (player["socket"] is not None or player.get("is_ai", False))
        and player["role"] in {"wolf", "seer", "doctor"}
    ]
    if any(seat not in room["actions"] for seat in actors):
        return

    wolf_votes = [
        room["actions"][seat] for seat, player in enumerate(room["players"])
        if player["alive"] and (player["socket"] is not None or player.get("is_ai", False))
        and player["role"] == "wolf" and seat in room["actions"]
    ]
    victim = None
    if wolf_votes:
        counts = {target: wolf_votes.count(target) for target in set(wolf_votes)}
        highest = max(counts.values())
        victim = random.choice([target for target, count in counts.items() if count == highest])
    saved = any(
        room["actions"].get(seat) == victim
        for seat, player in enumerate(room["players"])
        if player["alive"] and player["role"] == "doctor"
    )
    for seat, player in enumerate(room["players"]):
        if player["alive"] and player["role"] == "seer" and seat in room["actions"]:
            target = room["actions"][seat]
            role_name = "หมาป่า" if room["players"][target]["role"] == "wolf" else "ชาวบ้าน"
            player["private_note"] = f"ผลตรวจ: {room['players'][target]['name']} เป็น{role_name}"

    if victim is not None and not saved:
        room["players"][victim]["alive"] = False
        room["message"] = f"เช้าวันใหม่พบว่า {room['players'][victim]['name']} ถูกหมาป่ากิน"
    elif victim is not None:
        room["message"] = "หมาป่าพยายามล่า แต่หมอช่วยชีวิตไว้ได้"
    else:
        room["message"] = "คืนนี้ไม่มีผู้เล่นถูกกำจัด"

    room["actions"] = {}
    winner = werewolf_winner(room)
    if not winner and not any(
        player["alive"] and player["socket"] is not None and not player.get("is_ai", False)
        for player in room["players"]
    ):
        winner = "werewolves" if any(player["alive"] and player["role"] == "wolf" for player in room["players"]) else "villagers"
    if winner:
        room["phase"] = "ended"
        room["winner"] = winner
    else:
        room["phase"] = "day"
        room["votes"] = {}
        room["day"] += 1
        fill_werewolf_ai_votes(room)
    await start_werewolf_timer(room)
    await send_werewolf_state(room)


async def resolve_werewolf_vote(room: dict) -> None:
    voters = [
        seat for seat, player in enumerate(room["players"])
        if player["alive"] and (player["socket"] is not None or player.get("is_ai", False))
    ]
    if any(seat not in room["votes"] for seat in voters):
        return
    counts = {target: list(room["votes"].values()).count(target) for target in set(room["votes"].values())}
    highest = max(counts.values(), default=0)
    top = [target for target, count in counts.items() if count == highest]
    eliminated = random.choice(top) if len(top) == 1 else None
    if eliminated is None:
        room["message"] = "โหวตเสมอ ไม่มีใครถูกกำจัด"
    else:
        room["players"][eliminated]["alive"] = False
        room["message"] = f"เสียงส่วนใหญ่โหวตให้ {room['players'][eliminated]['name']} ออกจากเกม"
    room["votes"] = {}
    winner = werewolf_winner(room)
    if not winner and not any(
        player["alive"] and player["socket"] is not None and not player.get("is_ai", False)
        for player in room["players"]
    ):
        winner = "werewolves" if any(player["alive"] and player["role"] == "wolf" for player in room["players"]) else "villagers"
    if winner:
        room["phase"] = "ended"
        room["winner"] = winner
    else:
        room["phase"] = "night"
        room["actions"] = {}
        room["day"] += 1
        for player in room["players"]:
            player["private_note"] = ""
        fill_werewolf_ai_actions(room)
        actors = [
            seat for seat, player in enumerate(room["players"])
            if player["alive"] and (player["socket"] is not None or player.get("is_ai", False))
            and player["role"] in {"wolf", "seer", "doctor"}
        ]
        if all(seat in room["actions"] for seat in actors):
            await resolve_werewolf_night(room)
            return
    await start_werewolf_timer(room)
    await send_werewolf_state(room)


def fill_werewolf_ai_actions(room: dict) -> None:
    alive = [index for index, player in enumerate(room["players"]) if player["alive"]]
    for seat, player in enumerate(room["players"]):
        if not player.get("is_ai") or not player["alive"] or player["role"] not in {"wolf", "seer", "doctor"} or seat in room["actions"]:
            continue
        if player["role"] == "wolf":
            targets = [index for index in alive if room["players"][index]["role"] != "wolf"]
        elif player["role"] == "seer":
            known_wolves = {
                index for index, candidate in enumerate(room["players"])
                if f"ผลตรวจ: {candidate['name']} เป็นหมาป่า" in player["private_note"]
            }
            targets = [index for index in alive if index != seat and index not in known_wolves]
        else:
            targets = alive
        if targets:
            room["actions"][seat] = random.choice(targets)


def fill_werewolf_ai_votes(room: dict) -> None:
    alive = [index for index, player in enumerate(room["players"]) if player["alive"]]
    for seat, player in enumerate(room["players"]):
        if not player.get("is_ai") or not player["alive"] or seat in room["votes"]:
            continue
        targets = [index for index in alive if index != seat]
        if player["role"] == "wolf":
            villagers = [index for index in targets if room["players"][index]["role"] != "wolf"]
            if villagers:
                targets = villagers
        if targets:
            room["votes"][seat] = random.choice(targets)


@app.websocket("/ws/werewolf/{room_code}")
async def werewolf_socket(websocket: WebSocket, room_code: str) -> None:
    if not room_code.isalnum() or not 4 <= len(room_code) <= 8:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    code = room_code.upper()
    room = werewolf_rooms.setdefault(code, {
        "code": code,
        "players": [],
        "host": 0,
        "phase": "lobby",
        "day": 1,
        "actions": {},
        "votes": {},
        "message": "รอผู้เล่นเข้าห้อง (อย่างน้อย 5 คน)",
        "winner": None,
    })
    seat = None
    try:
        hello = await websocket.receive_json()
        token = hello.get("token")
        name = hello.get("name")
        if hello.get("type") != "join" or not isinstance(token, str) or not 8 <= len(token) <= 100:
            await websocket.send_json({"type": "error", "message": "ข้อมูลเข้าห้องไม่ถูกต้อง"})
            await websocket.close(code=1008)
            return
        seat = next((index for index, player in enumerate(room["players"]) if player["token"] == token), None)
        if seat is None:
            if room["phase"] != "lobby":
                await websocket.send_json({"type": "error", "message": "เกมเริ่มแล้ว ไม่สามารถเข้าร่วมใหม่ได้"})
                await websocket.close(code=1008)
                return
            if len(room["players"]) >= 12:
                await websocket.send_json({"type": "error", "message": "ห้องเต็มแล้ว (สูงสุด 12 คน)"})
                await websocket.close(code=1008)
                return
            seat = len(room["players"])
            room["players"].append({
                "token": token,
                "name": name.strip()[:32] if isinstance(name, str) and name.strip() else f"ผู้เล่น {seat + 1}",
                "socket": None,
                "role": None,
                "alive": True,
                "private_note": "",
            })
        player = room["players"][seat]
        old_socket = player["socket"]
        if old_socket is not None and old_socket is not websocket:
            await old_socket.close(code=1000)
        player["socket"] = websocket
        if isinstance(name, str) and name.strip():
            player["name"] = name.strip()[:32]
        await websocket.send_json(werewolf_snapshot(room, seat))
        await send_werewolf_state(room)

        while True:
            message = await websocket.receive_json()
            if not isinstance(message, dict):
                continue
            if message.get("type") in {"start", "start_ai"} and seat == room["host"] and room["phase"] == "lobby":
                if message.get("type") == "start_ai":
                    human_players = [item for item in room["players"] if not item.get("is_ai", False)]
                    if len(human_players) != 1:
                        await websocket.send_json({"type": "error", "message": "โหมดเล่นกับ AI ต้องมีผู้เล่นจริงเพียง 1 คน"})
                        continue
                    while sum(item.get("is_ai", False) for item in room["players"]) < 10:
                        bot_seat = len(room["players"])
                        room["players"].append({
                            "token": f"ai-{code}-{bot_seat}",
                            "name": f"AI {sum(item.get('is_ai', False) for item in room['players']) + 1}",
                            "socket": None,
                            "role": None,
                            "alive": True,
                            "private_note": "",
                            "is_ai": True,
                        })
                humans_connected = all(
                    item.get("is_ai", False) or item["socket"] is not None
                    for item in room["players"]
                )
                if len(room["players"]) < 5 or not humans_connected:
                    await websocket.send_json({"type": "error", "message": "ต้องมีผู้เล่นออนไลน์อย่างน้อย 5 คนจึงเริ่มได้"})
                    continue
                roles = ["wolf"] * max(1, min(3, len(room["players"]) // 4)) + ["seer", "doctor"]
                roles += ["villager"] * (len(room["players"]) - len(roles))
                random.shuffle(roles)
                for item, role in zip(room["players"], roles):
                    item["role"] = role
                    item["alive"] = True
                    item["private_note"] = ""
                room["phase"] = "night"
                room["day"] = 1
                room["actions"] = {}
                room["votes"] = {}
                room["winner"] = None
                room["message"] = "คืนที่ 1: บทบาทพิเศษเลือกเป้าหมาย"
                if message.get("type") == "start_ai":
                    fill_werewolf_ai_actions(room)
                await start_werewolf_timer(room)
                await send_werewolf_state(room)
                if message.get("type") == "start_ai":
                    await resolve_werewolf_night(room)
            elif message.get("type") == "action" and room["phase"] == "night":
                target = message.get("target")
                if (
                    not room["players"][seat]["alive"]
                    or room["players"][seat]["role"] not in {"wolf", "seer", "doctor"}
                    or seat in room["actions"]
                    or not isinstance(target, int)
                    or not 0 <= target < len(room["players"])
                    or not room["players"][target]["alive"]
                    or target == seat
                    or (room["players"][seat]["role"] == "wolf" and room["players"][target]["role"] == "wolf")
                ):
                    await websocket.send_json({"type": "error", "message": "เลือกเป้าหมายนี้ไม่ได้"})
                    continue
                room["actions"][seat] = target
                await websocket.send_json({"type": "notice", "message": "บันทึกการเลือกแล้ว"})
                await resolve_werewolf_night(room)
            elif message.get("type") == "vote" and room["phase"] == "day":
                target = message.get("target")
                if (
                    not room["players"][seat]["alive"]
                    or seat in room["votes"]
                    or not isinstance(target, int)
                    or not 0 <= target < len(room["players"])
                    or not room["players"][target]["alive"]
                    or target == seat
                ):
                    await websocket.send_json({"type": "error", "message": "โหวตเป้าหมายนี้ไม่ได้"})
                    continue
                room["votes"][seat] = target
                await websocket.send_json({"type": "notice", "message": "บันทึกคะแนนโหวตแล้ว"})
                await resolve_werewolf_vote(room)
    except WebSocketDisconnect:
        pass
    finally:
        if seat is not None and seat < len(room["players"]) and room["players"][seat]["socket"] is websocket:
            room["players"][seat]["socket"] = None
            if room["phase"] == "night":
                await resolve_werewolf_night(room)
            elif room["phase"] == "day":
                await resolve_werewolf_vote(room)
            else:
                await send_werewolf_state(room)
SCORE_DB = Path(os.environ.get("SCORE_DB", Path(__file__).with_name("game_scores.db")))
SCORE_DB.parent.mkdir(parents=True, exist_ok=True)

with sqlite3.connect(SCORE_DB) as connection:
    connection.execute(
        """CREATE TABLE IF NOT EXISTS game_scores (
            game TEXT NOT NULL,
            player_id TEXT NOT NULL,
            player_name TEXT NOT NULL,
            wins INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (game, player_id)
        )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS recorded_matches (
            game TEXT NOT NULL,
            room_code TEXT NOT NULL,
            match_id TEXT NOT NULL,
            PRIMARY KEY (game, room_code, match_id)
        )"""
    )


def top_scores(game_name: str) -> list[dict]:
    with sqlite3.connect(SCORE_DB) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            "SELECT player_name, wins FROM game_scores WHERE game = ? ORDER BY wins DESC, player_name LIMIT 10",
            (game_name,),
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/rankings/{game_name}")
async def rankings(game_name: str) -> JSONResponse:
    if game_name not in {"chess", "makhos", "uno"}:
        return JSONResponse({"detail": "ไม่พบเกม"}, status_code=404)
    return JSONResponse({"scores": top_scores(game_name)})


async def broadcast_room(room: dict, message: dict, exclude: int | None = None) -> None:
    for seat, player in enumerate(room["players"]):
        socket = player.get("socket")
        if seat != exclude and socket is not None:
            await socket.send_json(message)


@app.websocket("/ws/{game_name}/{room_code}")
async def game_room_socket(websocket: WebSocket, game_name: str, room_code: str) -> None:
    if game_name not in {"chess", "makhos", "uno"} or not room_code.isalnum() or not 4 <= len(room_code) <= 8:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    room_key = f"{game_name}:{room_code.upper()}"
    room = game_rooms.setdefault(
        room_key,
        {
            "game": game_name,
            "players": [{"token": None, "socket": None, "name": "ผู้เล่น"}, {"token": None, "socket": None, "name": "ผู้เล่น"}],
            "state": None,
            "result_recorded": False,
            "match_id": None,
        },
    )
    seat = None
    try:
        hello = await websocket.receive_json()
        token = hello.get("token")
        name = hello.get("name")
        if hello.get("type") != "join" or not isinstance(token, str) or not 8 <= len(token) <= 100:
            await websocket.send_json({"type": "error", "message": "ข้อมูลเข้าห้องไม่ถูกต้อง"})
            await websocket.close(code=1008)
            return

        seat = next((index for index, player in enumerate(room["players"]) if player["token"] == token), None)
        if seat is None:
            seat = next((index for index, player in enumerate(room["players"]) if player["token"] is None), None)
        if seat is None:
            await websocket.send_json({"type": "error", "message": "ห้องนี้มีผู้เล่นครบแล้ว"})
            await websocket.close(code=1008)
            return

        player = room["players"][seat]
        old_socket = player.get("socket")
        if old_socket is not None and old_socket is not websocket:
            await old_socket.close(code=1000)
        player["token"] = token
        player["socket"] = websocket
        player["name"] = name.strip()[:32] if isinstance(name, str) and name.strip() else "ผู้เล่น"
        await websocket.send_json({
            "type": "joined",
            "seat": seat,
            "state": room["state"],
            "players": [item.get("socket") is not None for item in room["players"]],
            "names": [item["name"] for item in room["players"]],
        })
        await broadcast_room(room, {"type": "presence", "seat": seat, "online": True, "name": player["name"]}, exclude=seat)

        while True:
            message = await websocket.receive_json()
            if not isinstance(message, dict):
                continue
            if message.get("type") == "state" and isinstance(message.get("state"), dict):
                state = message["state"]
                match_id = state.get("match_id")
                current_state = room["state"]
                if current_state is None:
                    accepted = seat == 0
                elif match_id != room["match_id"]:
                    accepted = seat == 0
                else:
                    expected_turn = current_state.get("turn", current_state.get("current_player"))
                    if game_name == "chess":
                        accepted = expected_turn == ("w" if seat == 0 else "b")
                    elif game_name == "makhos":
                        accepted = expected_turn == ("w" if seat == 0 else "b")
                    else:
                        accepted = expected_turn == seat
                if not accepted:
                    await websocket.send_json({"type": "state", "state": current_state})
                    continue
                room["state"] = state
                if match_id and match_id != room["match_id"]:
                    room["match_id"] = match_id
                    room["result_recorded"] = False
                await broadcast_room(room, {"type": "state", "state": room["state"]}, exclude=seat)
            elif message.get("type") == "result" and not room["result_recorded"]:
                winner = message.get("winner")
                match_id = message.get("match_id")
                if (
                    winner not in (0, 1)
                    or not isinstance(match_id, str)
                    or match_id != room["match_id"]
                    or not room["state"]
                    or room["state"].get("game_over") is not True
                    or room["state"].get("winner") != winner
                ):
                    continue
                winner_player = room["players"][winner]
                if not winner_player["token"]:
                    continue
                with sqlite3.connect(SCORE_DB) as connection:
                    inserted = connection.execute(
                        "INSERT OR IGNORE INTO recorded_matches (game, room_code, match_id) VALUES (?, ?, ?)",
                        (game_name, room_code.upper(), match_id),
                    ).rowcount
                    if inserted:
                        connection.execute(
                            """INSERT INTO game_scores (game, player_id, player_name, wins)
                               VALUES (?, ?, ?, 1)
                               ON CONFLICT(game, player_id) DO UPDATE SET
                                 player_name = excluded.player_name,
                                 wins = game_scores.wins + 1""",
                            (game_name, winner_player["token"], winner_player["name"]),
                        )
                room["result_recorded"] = True
                await broadcast_room(room, {"type": "rankings", "scores": top_scores(game_name)})
    except WebSocketDisconnect:
        pass
    finally:
        if seat is not None and room["players"][seat].get("socket") is websocket:
            room["players"][seat]["socket"] = None
            await broadcast_room(room, {"type": "presence", "seat": seat, "online": False})


@app.get("/", response_class=HTMLResponse)
async def home() -> str:
    return """
    <!DOCTYPE html>
    <html lang="th">
      <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <meta name="theme-color" content="#f5f4f0">
        <title>หมากรุก — วางแผนทุกตา</title>
        <link rel="preconnect" href="https://fonts.googleapis.com">
        <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
        <link href="https://fonts.googleapis.com/css2?family=Kanit:wght@300;400;500;600;700&display=swap" rel="stylesheet">
        <style>
          :root {
            font-family: "Kanit", sans-serif;
            color: #252b27;
            background: #f5f4f0;
            font-synthesis: none;
          }

          * { box-sizing: border-box; }

          body {
            min-width: 320px;
            min-height: 100vh;
            margin: 0;
            padding: 38px 20px 48px;
            background:
              radial-gradient(ellipse at 4% 5%, rgba(216, 226, 205, .6), transparent 34%),
              radial-gradient(ellipse at 100% 100%, rgba(229, 218, 198, .55), transparent 32%),
              #f5f4f0;
          }

          .app { width: min(100%, 1030px); margin: 0 auto; }

          header {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 20px;
            margin: 0 0 24px;
          }

          .brand { display: flex; align-items: center; gap: 13px; }

          .brand-mark {
            display: grid;
            width: 46px;
            height: 46px;
            place-items: center;
            border-radius: 15px;
            color: white;
            background: #344a3c;
            font-family: Georgia, serif;
            font-size: 30px;
          }

          h1 { margin: 0; font-size: 22px; font-weight: 600; }
          .tagline { margin: 1px 0 0; color: #81867d; font-size: 13px; }
          .game-link {
            padding: 9px 14px;
            border: 1px solid #e5e5dc;
            border-radius: 12px;
            color: #405744;
            background: #fff;
            font-size: 13px;
            text-decoration: none;
          }

          .layout {
            display: grid;
            grid-template-columns: minmax(0, 620px) minmax(250px, 1fr);
            align-items: start;
            gap: 22px;
          }

          .board-card, .panel {
            border: 1px solid #e8e6de;
            border-radius: 22px;
            background: rgba(255, 255, 255, .88);
            box-shadow: 0 14px 40px rgba(44, 49, 39, .07);
          }

          .board-card { padding: clamp(12px, 2.5vw, 22px); }

          .player {
            display: flex;
            align-items: center;
            gap: 10px;
            min-height: 42px;
            padding: 0 4px 12px;
            color: #596157;
            font-size: 14px;
          }

          .player.bottom { padding: 12px 4px 0; }

          .avatar {
            display: grid;
            width: 30px;
            height: 30px;
            place-items: center;
            border-radius: 50%;
            background: #eff0e9;
            font-size: 19px;
          }

          .turn-dot {
            width: 8px;
            height: 8px;
            margin-left: auto;
            border-radius: 50%;
            background: transparent;
          }

          .player.active .turn-dot { background: #73a16e; box-shadow: 0 0 0 4px #e6f0e2; }

          .board {
            display: grid;
            grid-template: repeat(8, minmax(0, 1fr)) / repeat(8, minmax(0, 1fr));
            overflow: hidden;
            border: 5px solid #38493d;
            border-radius: 5px;
            aspect-ratio: 1;
            box-shadow: 0 8px 20px rgba(41, 52, 43, .14);
          }

          .square {
            position: relative;
            display: grid;
            min-width: 0;
            place-items: center;
            padding: 0;
            border: 0;
            cursor: pointer;
            font-family: Georgia, "Segoe UI Symbol", serif;
            font-size: clamp(25px, 6vw, 56px);
            line-height: 1;
            -webkit-tap-highlight-color: transparent;
          }

          .square.light { background: #eeeadc; }
          .square.dark { background: #789078; }
          .square.selected { background: #d3ca68; }
          .square.last-move { background: #c6d18b; }
          .square.check { background: #d88073; }

          .square:focus-visible { z-index: 1; outline: 3px solid #e5a945; outline-offset: -3px; }

          .piece {
            position: relative;
            z-index: 1;
            filter: drop-shadow(0 1px 1px rgba(0, 0, 0, .2));
            transition: transform .12s ease;
          }

          .square:hover .piece { transform: scale(1.08); }
          .piece.white { color: #fffdf5; text-shadow: 0 1px 2px #3a473b, 1px 0 #3a473b, -1px 0 #3a473b; }
          .piece.black { color: #28332d; }

          .square.target::after {
            position: absolute;
            width: 23%;
            height: 23%;
            border-radius: 50%;
            background: rgba(38, 53, 42, .3);
            content: "";
          }

          .square.capture::after {
            position: absolute;
            inset: 5%;
            border: 5px solid rgba(151, 59, 49, .55);
            border-radius: 50%;
            content: "";
          }

          .coordinates {
            position: absolute;
            z-index: 2;
            top: 3px;
            left: 4px;
            color: rgba(36, 53, 41, .68);
            font: 600 10px/1 "Kanit", sans-serif;
            pointer-events: none;
          }

          .square.dark .coordinates { color: rgba(255, 255, 255, .78); }

          .panel { padding: 20px; }

          .section-title {
            margin: 0 0 10px;
            color: #343c34;
            font-size: 15px;
            font-weight: 500;
          }

          .mode-options { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }

          .mode-button, select, .action {
            min-height: 42px;
            border: 1px solid #e5e5dc;
            border-radius: 12px;
            color: #555d53;
            background: #fff;
            font: 400 13px "Kanit", sans-serif;
            cursor: pointer;
          }

          .mode-button { padding: 7px 8px; }

          .mode-button[aria-pressed="true"] {
            border-color: #506b55;
            color: #344a3c;
            background: #edf2eb;
            font-weight: 500;
          }

          .difficulty { margin-top: 17px; }

          .online-room {
            display: grid;
            grid-template-columns: 1fr auto;
            gap: 7px;
            margin-top: 16px;
            padding: 12px;
            border: 1px solid #e8e6de;
            border-radius: 13px;
            background: #fafaf7;
          }

          .online-room h2, .room-status { grid-column: 1 / -1; }
          .online-room h2 { margin: 0 0 2px; color: #343c34; font-size: 14px; font-weight: 500; }
          .room-input { min-width: 0; width: 100%; padding: 0 10px; border: 1px solid #e5e5dc; border-radius: 10px; font: 400 13px "Kanit", sans-serif; text-transform: uppercase; }
          .room-name { grid-column: 1 / -1; min-height: 36px; padding: 0 10px; border: 1px solid #e5e5dc; border-radius: 10px; font: 400 13px "Kanit", sans-serif; }
          .room-button { min-height: 38px; padding: 0 10px; border: 1px solid #e5e5dc; border-radius: 10px; color: #405744; background: #fff; font: 400 12px "Kanit", sans-serif; cursor: pointer; }
          .room-status { min-height: 18px; color: #858b7f; font-size: 11px; }
          .leaderboard { margin-top: 17px; }
          .leaderboard-list { display: grid; gap: 4px; max-height: 130px; overflow-y: auto; }
          .rank-row { display: flex; justify-content: space-between; gap: 8px; padding: 5px 7px; border-radius: 8px; color: #596157; background: #f7f7f3; font-size: 12px; }
          .rank-empty { color: #92978d; font-size: 12px; }

          select {
            width: 100%;
            margin-top: 2px;
            padding: 0 11px;
            cursor: pointer;
          }

          select:disabled { color: #a4a79f; background: #f7f7f4; cursor: not-allowed; }

          .status-box {
            display: flex;
            align-items: flex-start;
            gap: 10px;
            margin: 20px 0 16px;
            padding: 13px;
            border-radius: 13px;
            background: #f4f5ef;
          }

          .status-icon { font-size: 18px; line-height: 1.4; }
          .status-text { color: #4e574d; font-size: 13px; line-height: 1.6; }
          .status-text strong { display: block; color: #303a31; font-size: 14px; font-weight: 500; }
          .online-room { display: grid; grid-template-columns: 1fr auto; gap: 7px; margin: 15px 0; padding: 11px; border: 1px solid #e8e6de; border-radius: 12px; background: #fafaf7; }
          .online-room h2, .room-status { grid-column: 1/-1; }
          .online-room h2 { margin: 0 0 2px; color: #343c34; font-size: 14px; font-weight: 500; }
          .room-input { min-width: 0; width: 100%; padding: 0 9px; border: 1px solid #e5e5dc; border-radius: 9px; font: 400 12px "Kanit",sans-serif; text-transform: uppercase; }
          .room-name { grid-column: 1/-1; min-height: 34px; padding: 0 9px; border: 1px solid #e5e5dc; border-radius: 9px; font: 400 12px "Kanit",sans-serif; }
          .room-button { min-height: 36px; padding: 0 9px; border: 1px solid #e5e5dc; border-radius: 9px; color: #405744; background: #fff; font: 400 11px "Kanit",sans-serif; cursor: pointer; }
          .room-status { min-height: 16px; color: #858b7f; font-size: 10px; }
          .leaderboard { margin-top: 16px; }
          .leaderboard-list { display: grid; gap: 4px; max-height: 120px; overflow-y: auto; }
          .rank-row { display: flex; justify-content: space-between; gap: 8px; padding: 5px 7px; border-radius: 8px; color: #596157; background: #f7f7f3; font-size: 12px; }
          .rank-empty { color: #92978d; font-size: 12px; }
          .status-box.error { background: #fff0ed; }

          .actions { display: grid; grid-template-columns: 1fr 1fr; gap: 9px; }

          .action {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            gap: 6px;
            padding: 0 10px;
            transition: background .15s ease, transform .15s ease;
          }

          .action:hover:not(:disabled) { transform: translateY(-1px); background: #f4f5ef; }
          .action.primary { border-color: #344a3c; color: #fff; background: #344a3c; }
          .action.primary:hover:not(:disabled) { background: #405d49; }
          .action:disabled { color: #b0b2aa; cursor: not-allowed; }

          .move-heading {
            display: flex;
            align-items: baseline;
            justify-content: space-between;
            margin: 20px 0 8px;
          }

          .move-heading .section-title { margin: 0; }
          .move-count { color: #969a91; font-size: 12px; }

          .moves {
            display: grid;
            grid-template-columns: repeat(2, 1fr);
            align-content: start;
            gap: 2px 6px;
            max-height: 180px;
            overflow-y: auto;
            padding: 2px 4px 2px 0;
          }

          .move-row {
            display: flex;
            gap: 8px;
            min-width: 0;
            padding: 4px 6px;
            border-radius: 7px;
            color: #565e54;
            font-size: 12px;
          }

          .move-number { color: #a0a49b; }
          .move-san { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
          .empty-moves { grid-column: 1 / -1; padding: 8px 2px; color: #969a91; font-size: 12px; }

          .promotion {
            position: fixed;
            z-index: 5;
            inset: 0;
            display: grid;
            place-items: center;
            padding: 20px;
            background: rgba(27, 35, 29, .45);
          }

          .promotion[hidden] { display: none; }
          .promotion-dialog { width: min(100%, 330px); padding: 22px; border-radius: 18px; background: #fff; text-align: center; }
          .promotion-dialog h2 { margin: 0 0 15px; font-size: 17px; font-weight: 500; }
          .promotion-options { display: flex; justify-content: center; gap: 10px; }
          .promotion-choice { width: 56px; height: 56px; border: 1px solid #e5e5dc; border-radius: 12px; background: #f7f7f3; font: 40px Georgia, serif; cursor: pointer; }
          .promotion-choice:hover { background: #edf2eb; }

          .footnote { margin: 13px 0 0; color: #92978d; font-size: 12px; line-height: 1.65; }

          @media (max-width: 760px) {
            body { padding: 24px 14px 35px; }
            .layout { grid-template-columns: minmax(0, 1fr); gap: 14px; }
            .panel { display: grid; grid-template-columns: 1fr 1fr; gap: 0 16px; }
            .panel > .section-title, .panel > .mode-options, .panel > .difficulty,
            .panel > .status-box, .panel > .actions, .panel > .move-heading,
            .panel > .moves, .panel > .footnote, .panel > .online-room,
            .panel > .leaderboard { grid-column: 1 / -1; }
            .panel > .status-box { margin-top: 15px; }
            .moves { max-height: 140px; }
          }

          @media (max-width: 420px) {
            body { padding-right: 10px; padding-left: 10px; }
            header { margin-bottom: 16px; }
            .board-card { padding: 10px; }
            .square { font-size: clamp(24px, 10vw, 42px); }
            .panel { padding: 16px; }
          }

          @media (prefers-reduced-motion: reduce) {
            *, *::before, *::after { scroll-behavior: auto !important; transition-duration: .01ms !important; }
          }
        </style>
      </head>
      <body>
        <main class="app">
          <header>
            <div class="brand">
              <div class="brand-mark" aria-hidden="true">♞</div>
              <div>
                <h1>หมากรุก</h1>
                <p class="tagline">วางแผนให้ดี แล้วสนุกไปกับทุกตา</p>
              </div>
            </div>
            <a class="game-link" href="/makhos">เล่นหมากฮอสไทย →</a>
            <a class="game-link" href="/uno">เล่น UNO →</a>
            <a class="game-link" href="/werewolf">เล่น Werewolf →</a>
          </header>

          <div class="layout">
            <section class="board-card" aria-label="กระดานหมากรุก">
              <div class="player" id="black-player">
                <span class="avatar" aria-hidden="true">♚</span>
                <span id="black-name">ฝ่ายดำ</span>
                <span class="turn-dot" aria-hidden="true"></span>
              </div>
              <div class="board" id="board" role="group" aria-label="กระดานหมากรุก 8 คูณ 8"></div>
              <div class="player bottom active" id="white-player">
                <span class="avatar" aria-hidden="true">♔</span>
                <span id="white-name">ฝ่ายขาว</span>
                <span class="turn-dot" aria-hidden="true"></span>
              </div>
            </section>

            <aside class="panel" aria-label="ตัวเลือกเกม">
              <h2 class="section-title">เลือกโหมดการเล่น</h2>
              <div class="mode-options">
                <button class="mode-button" id="local-mode" type="button" aria-pressed="true">♙&nbsp; เล่น 2 คน</button>
                <button class="mode-button" id="ai-mode" type="button" aria-pressed="false">♟&nbsp; เล่นกับ AI</button>
              </div>

              <div class="difficulty">
                <h2 class="section-title">ความยากของ AI</h2>
                <select id="difficulty" aria-label="เลือกระดับความยากของ AI" disabled>
                  <option value="1">ง่าย</option>
                  <option value="2" selected>ปานกลาง</option>
                  <option value="3">ยาก</option>
                </select>
              </div>

              <section class="online-room" aria-label="เล่นออนไลน์กับเพื่อน">
                <h2>เล่นออนไลน์ข้ามเครื่อง</h2>
                <input class="room-name" id="player-name" maxlength="32" placeholder="ชื่อผู้เล่น" aria-label="ชื่อผู้เล่น">
                <input class="room-input" id="room-code" maxlength="6" placeholder="รหัสห้อง" aria-label="รหัสห้อง">
                <button class="room-button" id="join-room" type="button">เข้าร่วม</button>
                <button class="room-button" id="create-room" type="button">สร้างห้องใหม่</button>
                <button class="room-button" id="copy-room" type="button" disabled>คัดลอกรหัส</button>
                <span class="room-status" id="room-status" role="status" aria-live="polite">สร้างห้องแล้วส่งรหัสให้เพื่อน</span>
              </section>

              <div class="status-box" id="status-box" role="status" aria-live="polite">
                <span class="status-icon" id="status-icon" aria-hidden="true">♟</span>
                <div class="status-text" id="status-text"></div>
              </div>

              <div class="actions">
                <button class="action primary" id="new-game" type="button">↻&nbsp; เริ่มเกมใหม่</button>
                <button class="action" id="undo" type="button" disabled>↶&nbsp; ย้อนกลับ</button>
              </div>

              <div class="move-heading">
                <h2 class="section-title">ประวัติการเดิน</h2>
                <span class="move-count" id="move-count">0 ตา</span>
              </div>
              <div class="moves" id="moves" aria-label="ประวัติการเดิน"></div>
              <section class="leaderboard" aria-label="อันดับผู้เล่น">
                <h2 class="section-title">🏆 อันดับผู้ชนะหมากรุก</h2>
                <div class="leaderboard-list" id="leaderboard"></div>
              </section>
              <p class="footnote">คลิกตัวหมากเพื่อเลือก แล้วคลิกช่องที่ต้องการเดิน ช่องที่เดินได้จะแสดงเป็นจุด</p>
            </aside>
          </div>
        </main>

        <div class="promotion" id="promotion" hidden>
          <div class="promotion-dialog" role="dialog" aria-modal="true" aria-labelledby="promotion-title">
            <h2 id="promotion-title">เลือกตัวหมากที่จะเลื่อนขั้น</h2>
            <div class="promotion-options" id="promotion-options"></div>
          </div>
        </div>

        <script src="/game-controls.js"></script>
        <script type="module">
          import { Chess } from "https://cdn.jsdelivr.net/npm/chess.js@1.4.0/+esm";

          const game = new Chess();
          const symbols = {
            wk: "♔", wq: "♕", wr: "♖", wb: "♗", wn: "♘", wp: "♙",
            bk: "♚", bq: "♛", br: "♜", bb: "♝", bn: "♞", bp: "♟"
          };
          const pieceValues = { p: 100, n: 320, b: 330, r: 500, q: 900, k: 20000 };
          const boardElement = document.getElementById("board");
          const movesElement = document.getElementById("moves");
          const statusText = document.getElementById("status-text");
          const statusIcon = document.getElementById("status-icon");
          const statusBox = document.getElementById("status-box");
          const difficulty = document.getElementById("difficulty");
          const promotionElement = document.getElementById("promotion");
          let selectedSquare = null;
          let legalMoves = [];
          let lastMove = null;
          let mode = "local";
          let thinking = false;
          let pendingPromotion = null;
          let roomSocket = null;
          let roomSeat = null;
          let roomOnline = [false, false];
          let roomReady = false;
          let matchId = crypto.randomUUID();
          let resultSent = false;
          const roomStatus = document.getElementById("room-status");
          const playerNameInput = document.getElementById("player-name");
          playerNameInput.value = localStorage.getItem("gamePlayerName") || "";

          function setRoomStatus(message) {
            roomStatus.textContent = message;
          }

          function publishRoomState() {
            if (!roomSocket || roomSocket.readyState !== WebSocket.OPEN || mode !== "online") return;
            const winner = game.isCheckmate() ? (game.turn() === "w" ? 1 : 0) : null;
            roomSocket.send(JSON.stringify({
              type: "state",
              state: { match_id: matchId, pgn: game.pgn(), turn: game.turn(), game_over: game.isGameOver(), winner },
            }));
          }

          function renderRankings(scores) {
            const list = document.getElementById("leaderboard");
            list.replaceChildren();
            if (!scores.length) {
              const empty = document.createElement("span");
              empty.className = "rank-empty";
              empty.textContent = "ชวนเพื่อนเล่นเพื่อเริ่มสะสมอันดับ";
              list.append(empty);
              return;
            }
            scores.forEach((score, index) => {
              const row = document.createElement("div");
              row.className = "rank-row";
              const name = document.createElement("span");
              name.textContent = (index + 1) + ". " + score.player_name;
              const wins = document.createElement("strong");
              wins.textContent = score.wins + " ชนะ";
              row.append(name, wins);
              list.append(row);
            });
          }

          async function refreshRankings() {
            const response = await fetch("/api/rankings/chess");
            if (!response.ok) throw new Error("โหลดอันดับไม่สำเร็จ");
            renderRankings((await response.json()).scores);
          }

          function reportWinner() {
            if (mode !== "online" || resultSent || !roomSocket || roomSocket.readyState !== WebSocket.OPEN || !game.isGameOver()) return;
            if (game.isDraw()) return;
            resultSent = true;
            const winnerColor = game.turn() === "w" ? "b" : "w";
            roomSocket.send(JSON.stringify({
              type: "result",
              match_id: matchId,
              winner: winnerColor === "w" ? 0 : 1,
            }));
          }

          function enterRoom(code) {
            if (roomSocket) roomSocket.close();
            const roomCode = code.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 6);
            if (roomCode.length < 4) {
              setRoomStatus("กรอกรหัสห้องอย่างน้อย 4 ตัว");
              return;
            }
            const name = playerNameInput.value.trim().slice(0, 32) || "ผู้เล่น";
            localStorage.setItem("gamePlayerName", name);
            const tokenKey = "playerToken";
            let token = localStorage.getItem(tokenKey);
            if (!token) {
              token = crypto.randomUUID();
              localStorage.setItem(tokenKey, token);
            }
            const protocol = location.protocol === "https:" ? "wss:" : "ws:";
            roomSocket = new WebSocket(protocol + "//" + location.host + "/ws/chess/" + roomCode);
            setRoomStatus("กำลังเชื่อมต่อห้อง " + roomCode + "…");
            document.getElementById("room-code").value = roomCode;
            roomSocket.addEventListener("open", () => roomSocket.send(JSON.stringify({ type: "join", token, name })));
            roomSocket.addEventListener("message", (event) => {
              const message = JSON.parse(event.data);
              if (message.type === "error") {
                setRoomStatus(message.message);
                return;
              }
              if (message.type === "joined") {
                roomSeat = message.seat;
                roomOnline = message.players;
                roomReady = roomOnline.every(Boolean);
                mode = "online";
                document.getElementById("local-mode").setAttribute("aria-pressed", "false");
                document.getElementById("ai-mode").setAttribute("aria-pressed", "false");
                document.getElementById("difficulty").disabled = true;
                document.getElementById("copy-room").disabled = false;
                document.getElementById("create-room").disabled = true;
                setRoomStatus("ห้อง " + roomCode + " · คุณเล่นฝ่าย" + (roomSeat === 0 ? "ขาว" : "ดำ") + (roomReady ? " · เพื่อนเชื่อมต่อแล้ว" : " · รอเพื่อนเข้าร่วม"));
                if (message.state) {
                  game.reset();
                  if (message.state.pgn) game.loadPgn(message.state.pgn);
                  matchId = message.state.match_id;
                  const moves = game.history({ verbose: true });
                  lastMove = moves.length ? moves[moves.length - 1] : null;
                } else {
                  matchId = crypto.randomUUID();
                  publishRoomState();
                }
                render();
                reportWinner();
              } else if (message.type === "presence") {
                roomOnline[message.seat] = message.online;
                roomReady = roomOnline.every(Boolean);
                setRoomStatus("ห้อง " + roomCode + (roomReady ? " · เพื่อนเชื่อมต่อแล้ว" : " · รอเพื่อนเชื่อมต่อ"));
                render();
              } else if (message.type === "state" && message.state) {
                game.reset();
                if (message.state.pgn) game.loadPgn(message.state.pgn);
                matchId = message.state.match_id;
                resultSent = false;
                const moves = game.history({ verbose: true });
                lastMove = moves.length ? moves[moves.length - 1] : null;
                selectedSquare = null;
                legalMoves = [];
                render();
                reportWinner();
              } else if (message.type === "rankings") {
                renderRankings(message.scores);
              }
            });
            roomSocket.addEventListener("close", () => {
              roomReady = false;
              if (mode === "online") setRoomStatus("การเชื่อมต่อห้องหลุด · สร้างหรือเข้าร่วมห้องอีกครั้ง");
              render();
            });
          }

          document.getElementById("create-room").addEventListener("click", () => {
            const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
            let code = "";
            for (let index = 0; index < 6; index++) code += alphabet[Math.floor(Math.random() * alphabet.length)];
            enterRoom(code);
          });
          document.getElementById("join-room").addEventListener("click", () => enterRoom(document.getElementById("room-code").value));
          document.getElementById("copy-room").addEventListener("click", async () => {
            await navigator.clipboard.writeText(document.getElementById("room-code").value);
            setRoomStatus("คัดลอกรหัสห้องแล้ว ส่งให้เพื่อนได้เลย");
          });
          document.getElementById("room-code").addEventListener("keydown", (event) => {
            if (event.key === "Enter") enterRoom(event.currentTarget.value);
          });

          function squareName(row, col) {
            return String.fromCharCode(97 + col) + (8 - row);
          }

          function renderBoard() {
            const position = game.board();
            let checkedSquare = null;
            if (game.isCheck()) {
              const kingRow = position.findIndex((rank) => rank.some((piece) => piece && piece.type === "k" && piece.color === game.turn()));
              const kingCol = position[kingRow].findIndex((piece) => piece && piece.type === "k" && piece.color === game.turn());
              checkedSquare = squareName(kingRow, kingCol);
            }
            boardElement.replaceChildren();

            position.forEach((rank, row) => {
              rank.forEach((piece, col) => {
                const square = squareName(row, col);
                const button = document.createElement("button");
                const isLight = (row + col) % 2 === 0;
                button.type = "button";
                button.className = "square " + (isLight ? "light" : "dark");
                button.dataset.square = square;
                button.setAttribute("aria-label", square + (piece ? " " + piece.color + " " + piece.type : ""));
                if (square === selectedSquare) button.classList.add("selected");
                if (lastMove && (square === lastMove.from || square === lastMove.to)) button.classList.add("last-move");
                if (square === checkedSquare) button.classList.add("check");
                if (legalMoves.some((move) => move.to === square)) {
                  button.classList.add(piece ? "capture" : "target");
                }

                if (col === 0) {
                  const rankLabel = document.createElement("span");
                  rankLabel.className = "coordinates";
                  rankLabel.textContent = String(8 - row);
                  button.append(rankLabel);
                }
                if (row === 7) {
                  const fileLabel = document.createElement("span");
                  fileLabel.className = "coordinates";
                  fileLabel.style.top = "auto";
                  fileLabel.style.right = "4px";
                  fileLabel.style.left = "auto";
                  fileLabel.style.bottom = "3px";
                  fileLabel.textContent = String.fromCharCode(97 + col);
                  button.append(fileLabel);
                }
                if (piece) {
                  const pieceElement = document.createElement("span");
                  pieceElement.className = "piece " + (piece.color === "w" ? "white" : "black");
                  pieceElement.textContent = symbols[piece.color + piece.type];
                  button.append(pieceElement);
                }
                boardElement.append(button);
              });
            });
          }

          function renderStatus() {
            statusBox.classList.remove("error");
            let title;
            let detail;
            if (game.isCheckmate()) {
              title = "รุกฆาต!";
              detail = "ฝ่าย" + (game.turn() === "w" ? "ดำ" : "ขาว") + "เป็นผู้ชนะ";
            } else if (game.isStalemate()) {
              title = "เสมอ";
              detail = "ไม่มีตาที่เดินได้";
            } else if (game.isThreefoldRepetition()) {
              title = "เสมอ";
              detail = "ตำแหน่งเดิมเกิดขึ้นซ้ำ 3 ครั้ง";
            } else if (game.isInsufficientMaterial()) {
              title = "เสมอ";
              detail = "หมากที่เหลือไม่เพียงพอต่อการรุกฆาต";
            } else if (game.isDraw()) {
              title = "เสมอ";
              detail = "เกมจบด้วยผลเสมอ";
            } else if (mode === "online" && !roomReady) {
              title = "รอผู้เล่นอีกคน";
              detail = "ส่งรหัสห้องให้เพื่อนเพื่อเริ่มเล่น";
            } else if (thinking) {
              title = "AI กำลังคิด...";
              detail = "รอสักครู่ แล้วตาของคุณจะมาถึง";
            } else {
              title = "ตาของฝ่าย" + (game.turn() === "w" ? "ขาว" : "ดำ");
              detail = game.isCheck() ? "ระวัง! กำลังถูกรุก" : mode === "ai" && game.turn() === "w" ? "คุณกำลังเล่นฝ่ายขาว" : "เลือกตัวหมากเพื่อเดิน";
            }
            statusIcon.textContent = game.isCheckmate() ? "♚" : game.isCheck() ? "!" : thinking ? "…" : "♟";
            statusText.replaceChildren();
            const heading = document.createElement("strong");
            heading.textContent = title;
            const description = document.createElement("span");
            description.textContent = detail;
            statusText.append(heading, description);
          }

          function renderMoves() {
            const history = game.history();
            movesElement.replaceChildren();
            document.getElementById("move-count").textContent = Math.ceil(history.length / 2) + " ตา";
            if (!history.length) {
              const empty = document.createElement("span");
              empty.className = "empty-moves";
              empty.textContent = "ยังไม่มีการเดิน";
              movesElement.append(empty);
              return;
            }
            for (let index = 0; index < history.length; index += 2) {
              const row = document.createElement("div");
              row.className = "move-row";
              const number = document.createElement("span");
              number.className = "move-number";
              number.textContent = (Math.floor(index / 2) + 1) + ".";
              const white = document.createElement("span");
              white.className = "move-san";
              white.textContent = history[index];
              row.append(number, white);
              if (history[index + 1]) {
                const black = document.createElement("span");
                black.className = "move-san";
                black.textContent = history[index + 1];
                row.append(black);
              }
              movesElement.append(row);
            }
            movesElement.scrollTop = movesElement.scrollHeight;
          }

          function renderPlayers() {
            const whiteActive = game.turn() === "w" && !game.isGameOver();
            const blackActive = game.turn() === "b" && !game.isGameOver();
            document.getElementById("white-player").classList.toggle("active", whiteActive);
            document.getElementById("black-player").classList.toggle("active", blackActive);
            document.getElementById("white-name").textContent = mode === "ai" ? "คุณ · ฝ่ายขาว" : mode === "online" ? (roomSeat === 0 ? "คุณ · ฝ่ายขาว" : "เพื่อน · ฝ่ายขาว") : "ฝ่ายขาว";
            document.getElementById("black-name").textContent = mode === "ai" ? "AI · ฝ่ายดำ" : mode === "online" ? (roomSeat === 1 ? "คุณ · ฝ่ายดำ" : "เพื่อน · ฝ่ายดำ") : "ฝ่ายดำ";
            document.getElementById("undo").disabled = game.history().length === 0 || thinking || mode === "online";
          }

          function render() {
            renderBoard();
            renderStatus();
            renderMoves();
            renderPlayers();
            window.gameControls.setTurn(
              "chess:" + matchId + ":" + mode + ":" + game.turn(),
              game.turn() === "w" ? "ฝ่ายขาว" : "ฝ่ายดำ",
              !game.isGameOver() && (mode !== "online" || roomReady),
            );
          }

          function showPromotion(from, to) {
            pendingPromotion = { from, to };
            const options = document.getElementById("promotion-options");
            options.replaceChildren();
            for (const type of ["q", "r", "b", "n"]) {
              const button = document.createElement("button");
              button.type = "button";
              button.className = "promotion-choice";
              button.textContent = symbols[game.turn() + type];
              button.setAttribute("aria-label", ({ q: "ควีน", r: "เรือ", b: "บิชอป", n: "ม้า" })[type]);
              button.addEventListener("click", () => {
                const move = game.move({ from, to, promotion: type });
                lastMove = move;
                selectedSquare = null;
                legalMoves = [];
                pendingPromotion = null;
                promotionElement.hidden = true;
                afterMove();
              }, { once: true });
              options.append(button);
            }
            promotionElement.hidden = false;
          }

          function handleSquareClick(square) {
            if (thinking || game.isGameOver() || pendingPromotion) return;
            if (mode === "online" && (!roomReady || (game.turn() === "w" ? 0 : 1) !== roomSeat)) return;
            if (mode === "ai" && game.turn() === "b") return;

            if (selectedSquare) {
              const candidates = legalMoves.filter((move) => move.to === square);
              if (candidates.length) {
                if (candidates.some((move) => move.promotion)) {
                  showPromotion(selectedSquare, square);
                  return;
                }
                lastMove = game.move({ from: selectedSquare, to: square });
                selectedSquare = null;
                legalMoves = [];
                afterMove();
                return;
              }
            }

            const piece = game.get(square);
            if (piece && piece.color === game.turn()) {
              selectedSquare = square;
              legalMoves = game.moves({ square, verbose: true });
            } else {
              selectedSquare = null;
              legalMoves = [];
            }
            render();
          }

          function evaluatePosition() {
            if (game.isCheckmate()) return game.turn() === "b" ? -100000 : 100000;
            let score = 0;
            for (const rank of game.board()) {
              for (const piece of rank) {
                if (piece) score += (piece.color === "b" ? 1 : -1) * pieceValues[piece.type];
              }
            }
            return score;
          }

          function search(depth, alpha, beta, maximizing) {
            if (depth === 0 || game.isGameOver()) return evaluatePosition();
            const moves = game.moves({ verbose: true });
            if (maximizing) {
              let best = -Infinity;
              for (const move of moves) {
                game.move(move);
                best = Math.max(best, search(depth - 1, alpha, beta, false));
                game.undo();
                alpha = Math.max(alpha, best);
                if (beta <= alpha) break;
              }
              return best;
            }
            let best = Infinity;
            for (const move of moves) {
              game.move(move);
              best = Math.min(best, search(depth - 1, alpha, beta, true));
              game.undo();
              beta = Math.min(beta, best);
              if (beta <= alpha) break;
            }
            return best;
          }

          function chooseAiMove() {
            const depth = Number(difficulty.value);
            const moves = game.moves({ verbose: true });
            let bestScore = Infinity;
            let bestMoves = [];
            for (const move of moves) {
              game.move(move);
              const score = search(depth - 1, -Infinity, Infinity, true);
              game.undo();
              if (score < bestScore) {
                bestScore = score;
                bestMoves = [move];
              } else if (score === bestScore) {
                bestMoves.push(move);
              }
            }
            return bestMoves[Math.floor(Math.random() * bestMoves.length)];
          }

          function afterMove() {
            window.gameControls.playSound("move");
            render();
            publishRoomState();
            reportWinner();
            if (mode === "ai" && game.turn() === "b" && !game.isGameOver()) {
              thinking = true;
              render();
              window.setTimeout(() => {
                const move = chooseAiMove();
                if (move) lastMove = game.move(move);
                thinking = false;
                render();
              }, 180);
            }
          }

          boardElement.addEventListener("click", (event) => {
            const square = event.target.closest("[data-square]");
            if (square) handleSquareClick(square.dataset.square);
          });

          document.getElementById("local-mode").addEventListener("click", () => {
            if (roomSocket) roomSocket.close();
            roomSocket = null;
            roomReady = false;
            mode = "local";
            document.getElementById("local-mode").setAttribute("aria-pressed", "true");
            document.getElementById("ai-mode").setAttribute("aria-pressed", "false");
            difficulty.disabled = true;
            render();
          });

          document.getElementById("ai-mode").addEventListener("click", () => {
            if (roomSocket) roomSocket.close();
            roomSocket = null;
            roomReady = false;
            mode = "ai";
            document.getElementById("local-mode").setAttribute("aria-pressed", "false");
            document.getElementById("ai-mode").setAttribute("aria-pressed", "true");
            difficulty.disabled = false;
            if (game.turn() === "b" && !game.isGameOver()) {
              document.getElementById("new-game").click();
              return;
            }
            render();
          });

          document.getElementById("new-game").addEventListener("click", () => {
            if (mode === "online" && roomSeat !== 0) return;
            game.reset();
            selectedSquare = null;
            legalMoves = [];
            lastMove = null;
            thinking = false;
            pendingPromotion = null;
            matchId = crypto.randomUUID();
            resultSent = false;
            promotionElement.hidden = true;
            render();
            publishRoomState();
          });

          document.getElementById("undo").addEventListener("click", () => {
            if (thinking || mode === "online") return;
            game.undo();
            if (mode === "ai" && game.turn() === "b") game.undo();
            selectedSquare = null;
            legalMoves = [];
            const history = game.history({ verbose: true });
            lastMove = history.length ? history[history.length - 1] : null;
            render();
          });

          render();
          refreshRankings();
        </script>
      </body>
    </html>
    """


@app.get("/werewolf", response_class=HTMLResponse)
async def werewolf() -> str:
    return """
    <!DOCTYPE html>
    <html lang="th">
      <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <meta name="theme-color" content="#252c29">
        <title>Werewolf — เกมหมาป่าในหมู่เรา</title>
        <link rel="preconnect" href="https://fonts.googleapis.com">
        <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
        <link href="https://fonts.googleapis.com/css2?family=Kanit:wght@300;400;500;600;700&display=swap" rel="stylesheet">
        <style>
          :root { font-family: "Kanit", sans-serif; color: #252b27; background: #f3f2ed; }
          * { box-sizing: border-box; }
          body { min-width: 320px; min-height: 100vh; margin: 0; padding: 28px 16px 42px; background: radial-gradient(ellipse at 10% 5%,#dfe5da,transparent 35%),#f3f2ed; }
          .app { width: min(100%,760px); margin: 0 auto; }
          header { display:flex; align-items:center; justify-content:space-between; gap:14px; margin-bottom:20px; }
          .brand { display:flex; align-items:center; gap:12px; }
          .mark { display:grid; width:46px; height:46px; place-items:center; border-radius:15px; color:#fff; background:#344a3c; font-size:24px; }
          h1 { margin:0; font-size:22px; font-weight:600; }
          .tagline { margin:1px 0 0; color:#81867d; font-size:13px; }
          nav { display:flex; gap:12px; }
          nav a { color:#53634f; font-size:13px; text-decoration:none; }
          .card { padding:clamp(16px,4vw,28px); border:1px solid #e8e6de; border-radius:21px; background:rgba(255,255,255,.92); box-shadow:0 14px 40px #2c31270d; }
          .room-tools { display:grid; grid-template-columns:1fr auto auto auto; gap:8px; padding:12px; border:1px solid #e8e6de; border-radius:13px; background:#fafaf7; }
          input { min-width:0; min-height:40px; padding:0 11px; border:1px solid #e3e3da; border-radius:10px; font:400 13px "Kanit",sans-serif; }
          #player-name { grid-column:1/-1; }
          #room-code { text-transform:uppercase; }
          button { min-height:40px; padding:0 13px; border:1px solid #e2e4dc; border-radius:10px; color:#4c5c4d; background:#fff; font:400 13px "Kanit",sans-serif; cursor:pointer; }
          button:hover:not(:disabled) { background:#eff2eb; }
          button.primary { border-color:#344a3c; color:#fff; background:#344a3c; }
          button.primary:hover:not(:disabled) { background:#435c48; }
          button:disabled { color:#a4a79f; cursor:not-allowed; }
          .room-status { grid-column:1/-1; min-height:18px; color:#858b7f; font-size:12px; }
          .round-status { margin:20px 0 14px; padding:17px; border-radius:15px; color:#fff; background:linear-gradient(120deg,#344a3c,#536b58); text-align:center; }
          .round-status strong { display:block; font-size:20px; font-weight:500; }
          .round-status span { display:block; margin-top:3px; color:#e1e9df; font-size:13px; }
          .role { margin:14px 0; padding:16px; border:1px dashed #dedfd6; border-radius:14px; background:#fafaf7; text-align:center; }
          .role strong { display:block; color:#344a3c; font-size:19px; font-weight:500; }
          .role span { color:#777f74; font-size:12px; }
          .section-title { margin:18px 0 9px; color:#343c34; font-size:15px; font-weight:500; }
          .players { display:grid; grid-template-columns:repeat(auto-fit,minmax(145px,1fr)); gap:8px; }
          .player { display:flex; align-items:center; gap:8px; min-height:43px; padding:8px 10px; border:1px solid #e9e9e2; border-radius:11px; color:#475046; background:#fff; font-size:13px; }
          .player.me { border-color:#9eaf99; background:#f0f4ee; }
          .player.dead { color:#a0a39d; background:#f2f1ed; text-decoration:line-through; }
          .player .dot { width:8px; height:8px; flex:none; border-radius:50%; background:#79a374; }
          .player .dot.offline { background:#c7c9c1; }
          .player .seat { margin-left:auto; color:#8d9289; font-size:11px; }
          .action-panel { margin-top:18px; padding:15px; border-radius:14px; background:#f5f6f1; }
          .targets { display:flex; flex-wrap:wrap; gap:8px; }
          .target-button { min-width:100px; }
          .help { margin:14px 0 0; color:#92978d; font-size:12px; line-height:1.7; }
          .hidden { display:none !important; }
          @media(max-width:520px) { body{padding:18px 10px 30px} header{align-items:flex-start} nav{flex-direction:column;gap:4px;text-align:right} .room-tools{grid-template-columns:1fr 1fr} #room-code{grid-column:1/-1} .players{grid-template-columns:repeat(2,minmax(0,1fr))} }
        </style>
      </head>
      <body>
        <main class="app">
          <header>
            <div class="brand"><div class="mark" aria-hidden="true">🐺</div><div><h1>Werewolf</h1><p class="tagline">ใครคือหมาป่าที่ซ่อนอยู่ในหมู่เรา?</p></div></div>
            <nav aria-label="เกมอื่น"><a href="/">← หมากรุก</a><a href="/makhos">หมากฮอส</a><a href="/uno">UNO</a></nav>
          </header>
          <section class="card">
            <div class="room-tools">
              <input id="player-name" maxlength="32" placeholder="ชื่อของคุณ" aria-label="ชื่อของคุณ">
              <input id="room-code" maxlength="6" placeholder="รหัสห้อง" aria-label="รหัสห้อง">
              <button id="join-room" type="button">เข้าห้อง</button>
              <button id="create-room" class="primary" type="button">สร้างห้อง</button>
              <button id="copy-room" type="button" disabled>คัดลอกรหัส</button>
              <div id="room-status" class="room-status" role="status" aria-live="polite">สร้างห้องแล้วชวนเพื่อนอย่างน้อย 4 คน</div>
            </div>
            <div class="round-status" aria-live="polite"><strong id="phase-title">ยังไม่ได้เข้าห้อง</strong><span id="phase-message">เกมนี้เล่นได้ 5–12 คน บทบาทของคุณจะแสดงให้เห็นคนเดียว</span></div>
            <div id="role-card" class="role hidden"><strong id="role-title"></strong><span id="role-description"></span></div>
            <h2 class="section-title">ผู้เล่นในห้อง</h2>
            <div id="players" class="players"></div>
            <div id="lobby-panel" class="action-panel">
              <p class="help">เลือกเล่นกับเพื่อนเมื่อมีผู้เล่นออนไลน์อย่างน้อย 5 คน หรือเล่นคนเดียวกับ AI 10 คน รวม 11 ผู้เล่น</p>
              <button id="start-game" class="primary" type="button" disabled>เริ่มเกม (เจ้าของห้อง)</button>
              <button id="start-ai" type="button" disabled>เล่นกับ AI</button>
            </div>
            <div id="action-panel" class="action-panel hidden">
              <h2 id="action-title" class="section-title"></h2>
              <div id="targets" class="targets"></div>
              <p id="action-help" class="help"></p>
            </div>
            <p class="help">กลางคืน: หมาป่าเลือกเหยื่อ, หมอเลือกช่วยชีวิต, ผู้หยั่งรู้ตรวจสอบบทบาท · กลางวัน: ผู้เล่นที่ยังอยู่โหวตขับไล่ผู้ต้องสงสัย · ชาวบ้านชนะเมื่อกำจัดหมาป่าหมด ส่วนหมาป่าชนะเมื่อมีจำนวนเท่าหรือมากกว่าฝ่ายชาวบ้าน</p>
          </section>
        </main>
        <script src="/game-controls.js"></script>
        <script>
          const roleLabels = { wolf:"หมาป่า", seer:"ผู้หยั่งรู้", doctor:"หมอ", villager:"ชาวบ้าน" };
          const roleDescriptions = {
            wolf:"เลือกผู้เล่นที่ยังมีชีวิตหนึ่งคนเป็นเหยื่อ (หมาป่าเลือกกันเองไม่ได้)",
            seer:"เลือกผู้เล่นหนึ่งคนเพื่อตรวจสอบว่าเป็นหมาป่าหรือไม่",
            doctor:"เลือกผู้เล่นหนึ่งคนเพื่อช่วยให้รอดจากการถูกล่า",
            villager:"ไม่มีบทบาทพิเศษ ใช้เบาะแสและการพูดคุยเพื่อหาหมาป่า",
          };
          let socket = null;
          let state = null;
          let seat = null;
          let token = localStorage.getItem("playerToken");
          if (!token) { token = crypto.randomUUID(); localStorage.setItem("playerToken", token); }
          const nameInput = document.getElementById("player-name");
          const codeInput = document.getElementById("room-code");
          const roomStatus = document.getElementById("room-status");
          nameInput.value = localStorage.getItem("gamePlayerName") || "";

          function send(payload) {
            if (socket && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(payload));
          }

          function connect(code) {
            if (socket) socket.close();
            code = code.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 6);
            if (code.length < 4) { roomStatus.textContent = "กรอกรหัสห้องอย่างน้อย 4 ตัว"; return; }
            const name = nameInput.value.trim().slice(0, 32) || "ผู้เล่น";
            localStorage.setItem("gamePlayerName", name);
            codeInput.value = code;
            roomStatus.textContent = "กำลังเชื่อมต่อห้อง " + code + "…";
            const protocol = location.protocol === "https:" ? "wss:" : "ws:";
            socket = new WebSocket(protocol + "//" + location.host + "/ws/werewolf/" + code);
            socket.addEventListener("open", () => send({ type:"join", token, name }));
            socket.addEventListener("message", (event) => {
              const message = JSON.parse(event.data);
              if (message.type === "error" || message.type === "notice") {
                roomStatus.textContent = message.message;
                return;
              }
              if (message.type === "state") {
                state = message;
                seat = message.seat;
                roomStatus.textContent = "ห้อง " + message.room + " · ผู้เล่น " +
                  message.players.filter((player) => player.connected).length + "/" + message.players.length + " คนออนไลน์";
                document.getElementById("copy-room").disabled = false;
                render();
              }
            });
            socket.addEventListener("close", () => { roomStatus.textContent = "การเชื่อมต่อขาดหาย · ลองเข้าห้องอีกครั้ง"; });
          }

          function render() {
            if (!state) return;
            window.gameControls.setDeadline(
              state.deadline,
              state.phase === "night" || state.phase === "day"
                ? state.room + ":" + state.phase + ":" + state.day
                : null,
              state.phase === "night" ? "กลางคืน" : "กลางวัน",
            );
            const phaseTitle = document.getElementById("phase-title");
            const phaseMessage = document.getElementById("phase-message");
            const roleCard = document.getElementById("role-card");
            const playersElement = document.getElementById("players");
            const lobby = document.getElementById("lobby-panel");
            const actions = document.getElementById("action-panel");
            phaseTitle.textContent = state.phase === "lobby" ? "รอผู้เล่น · ห้อง " + state.room
              : state.phase === "night" ? "🌙 กลางคืน · คืนที่ " + state.day
              : state.phase === "day" ? "☀️ กลางวัน · วันที่ " + state.day
              : state.winner === "villagers" ? "ชาวบ้านชนะ! 🎉" : "หมาป่าชนะ! 🐺";
            phaseMessage.textContent = state.message || "";
            roleCard.classList.toggle("hidden", !state.role || state.phase === "lobby");
            if (state.role) {
              document.getElementById("role-title").textContent = "บทบาทของคุณ: " + roleLabels[state.role];
              document.getElementById("role-description").textContent = state.private_note || roleDescriptions[state.role];
            }
            playersElement.replaceChildren();
            state.players.forEach((player, index) => {
              const item = document.createElement("div");
              item.className = "player" + (player.alive ? "" : " dead") + (index === seat ? " me" : "");
              const dot = document.createElement("span");
              dot.className = "dot" + (player.connected ? "" : " offline");
              const name = document.createElement("span");
              name.textContent = player.name + (player.is_ai ? " 🤖" : "") + (index === seat ? " (คุณ)" : "");
              const label = document.createElement("span");
              label.className = "seat";
              label.textContent = player.alive ? (player.connected ? "อยู่" : "หลุด") : "ออกแล้ว";
              item.append(dot, name, label);
              playersElement.append(item);
            });

            const isLobby = state.phase === "lobby";
            lobby.classList.toggle("hidden", !isLobby);
            document.getElementById("start-game").disabled = seat !== state.host ||
              state.players.length < 5 || state.players.some((player) => !player.connected);
            document.getElementById("start-ai").disabled = seat !== state.host || state.players.some((player) => !player.connected);
            actions.classList.toggle("hidden", isLobby || state.phase === "ended");
            if (isLobby || state.phase === "ended") return;
            const title = document.getElementById("action-title");
            const help = document.getElementById("action-help");
            const targets = document.getElementById("targets");
            targets.replaceChildren();
            const me = state.players[seat];
            if (!me || !me.alive) {
              title.textContent = "คุณออกจากเกมแล้ว";
              help.textContent = "รอดูผลเกมได้เลย";
              return;
            }
            let candidates = [];
            let actionType = "";
            if (state.phase === "night" && ["wolf","seer","doctor"].includes(state.role)) {
              actionType = "action";
              candidates = state.players.map((player, index) => ({ player, index }))
                .filter(({ player, index }) => player.alive && index !== seat &&
                  !(state.role === "wolf" && state.wolf_teammates.includes(index)));
              title.textContent = state.role === "wolf" ? "หมาป่า: เลือกเหยื่อ"
                : state.role === "seer" ? "ผู้หยั่งรู้: เลือกตรวจสอบ" : "หมอ: เลือกช่วยชีวิต";
              help.textContent = state.submitted ? "บันทึกการเลือกแล้ว รอผู้เล่นบทบาทพิเศษคนอื่น" : roleDescriptions[state.role];
            } else if (state.phase === "day") {
              actionType = "vote";
              candidates = state.players.map((player, index) => ({ player, index }))
                .filter(({ player, index }) => player.alive && index !== seat);
              title.textContent = "โหวตผู้ต้องสงสัย";
              help.textContent = state.submitted ? "รับคะแนนโหวตแล้ว รอผู้เล่นคนอื่น" : "เลือกผู้เล่นหนึ่งคนที่ต้องการโหวตให้ออกจากหมู่บ้าน";
            } else {
              title.textContent = state.phase === "night" ? "คุณรอให้บทบาทพิเศษลงมือ" : "รอผลโหวต";
              help.textContent = "เมื่อผู้เล่นที่ยังอยู่ดำเนินการครบ ระบบจะเปลี่ยนช่วงให้อัตโนมัติ";
            }
            candidates.forEach(({ player, index }) => {
              const button = document.createElement("button");
              button.type = "button";
              button.className = "target-button";
              button.textContent = player.name;
              button.disabled = state.submitted;
              button.addEventListener("click", () => send({ type: actionType, target: index }));
              targets.append(button);
            });
          }

          document.getElementById("create-room").addEventListener("click", () => {
            const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
            let code = "";
            for (let i = 0; i < 6; i++) code += alphabet[Math.floor(Math.random() * alphabet.length)];
            connect(code);
          });
          document.getElementById("join-room").addEventListener("click", () => connect(codeInput.value));
          codeInput.addEventListener("keydown", (event) => { if (event.key === "Enter") connect(codeInput.value); });
          document.getElementById("copy-room").addEventListener("click", async () => {
            await navigator.clipboard.writeText(codeInput.value);
            roomStatus.textContent = "คัดลอกรหัสแล้ว ส่งให้เพื่อนได้เลย";
          });
          document.getElementById("start-game").addEventListener("click", () => send({ type:"start" }));
          document.getElementById("start-ai").addEventListener("click", () => send({ type:"start_ai" }));
        </script>
      </body>
    </html>
    """


@app.get("/uno", response_class=HTMLResponse)
async def uno() -> str:
    return """
    <!DOCTYPE html>
    <html lang="th">
      <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <meta name="theme-color" content="#f5f4f0">
        <title>UNO — ไพ่ใบเดียวก็พลิกเกมได้</title>
        <link rel="preconnect" href="https://fonts.googleapis.com">
        <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
        <link href="https://fonts.googleapis.com/css2?family=Kanit:wght@300;400;500;600;700&display=swap" rel="stylesheet">
        <style>
          :root { font-family: "Kanit", sans-serif; color: #252b27; background: #f5f4f0; }
          * { box-sizing: border-box; }
          body {
            min-width: 320px;
            min-height: 100vh;
            margin: 0;
            padding: 30px 18px 44px;
            background:
              radial-gradient(ellipse at 4% 5%, rgba(216, 226, 205, .6), transparent 34%),
              radial-gradient(ellipse at 100% 100%, rgba(229, 218, 198, .55), transparent 32%),
              #f5f4f0;
          }
          .app { width: min(100%, 950px); margin: 0 auto; }
          header { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 22px; }
          .brand { display: flex; align-items: center; gap: 12px; }
          .brand-mark { display: grid; width: 46px; height: 46px; place-items: center; border-radius: 15px; color: #fff; background: #344a3c; font-size: 19px; font-weight: 700; }
          h1 { margin: 0; font-size: 22px; font-weight: 600; }
          .tagline { margin: 1px 0 0; color: #81867d; font-size: 13px; }
          .nav-links { display: flex; gap: 15px; }
          .nav-links a { color: #53634f; font-size: 13px; text-decoration: none; }
          .table { display: grid; gap: 16px; padding: clamp(16px, 4vw, 30px); border: 1px solid #e8e6de; border-radius: 22px; background: rgba(255,255,255,.9); box-shadow: 0 14px 40px rgba(44,49,39,.07); }
          .player-area { display: grid; justify-items: center; gap: 8px; }
          .player-label { display: flex; align-items: center; gap: 9px; color: #535b51; font-size: 14px; }
          .player-label strong { font-weight: 500; }
          .count { padding: 3px 9px; border-radius: 99px; color: #5c6458; background: #eff0e9; font-size: 12px; }
          .active .player-label strong { color: #344a3c; }
          .active .count { color: #fff; background: #536b58; }
          .opponent-hand { display: flex; justify-content: center; min-height: 72px; }
          .back-card { display: grid; width: 43px; height: 64px; place-items: center; margin-left: -13px; border: 2px solid #fff; border-radius: 9px; color: #fff; background: #344a3c; box-shadow: 0 2px 6px #0002; font-size: 19px; }
          .back-card:first-child { margin-left: 0; }
          .center-area { display: flex; align-items: center; justify-content: center; gap: clamp(18px, 7vw, 55px); min-height: 145px; padding: 8px 0; }
          .pile { display: grid; justify-items: center; gap: 8px; color: #798075; font-size: 12px; }
          .pile-card, .uno-card { position: relative; display: grid; width: 82px; height: 122px; place-items: center; border: 4px solid #fff; border-radius: 13px; box-shadow: 0 5px 12px rgba(0,0,0,.2); }
          .pile-card { color: #fff; background: #344a3c; cursor: pointer; font-size: 22px; }
          .pile-card:disabled { opacity: .5; cursor: not-allowed; }
          .uno-card { overflow: hidden; color: white; font: 600 26px "Kanit", sans-serif; text-shadow: 0 1px 2px #0005; }
          .uno-card::before { position: absolute; width: 55px; height: 87px; border: 2px solid rgba(255,255,255,.82); border-radius: 50%; background: rgba(255,255,255,.15); content: ""; transform: rotate(30deg); }
          .uno-card span { position: relative; z-index: 1; }
          .red { background: #df4b43; }
          .blue { background: #3478c8; }
          .green { background: #32905f; }
          .yellow { background: #eabf35; color: #303020; }
          .black-card { background: conic-gradient(#df4b43 0 25%, #3478c8 0 50%, #32905f 0 75%, #eabf35 0); }
          .direction { color: #64705e; font-size: 13px; }
          .message { min-height: 24px; color: #4e574d; font-size: 14px; text-align: center; }
          .hand-area { display: grid; gap: 10px; }
          .hand-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; color: #343c34; font-size: 14px; }
          .hand-heading small { color: #92978d; font-size: 12px; }
          .hand { display: flex; align-items: center; justify-content: center; min-height: 142px; overflow-x: auto; padding: 8px 6px 12px; }
          .hand .uno-card { flex: 0 0 76px; width: 76px; height: 112px; margin-left: -13px; cursor: pointer; transition: transform .15s ease, margin .15s ease; }
          .hand .uno-card:first-child { margin-left: 0; }
          .hand .uno-card:hover:not(:disabled), .hand .uno-card:focus-visible { z-index: 2; margin-right: 7px; transform: translateY(-10px); }
          .hand .uno-card:disabled { cursor: not-allowed; filter: saturate(.55); opacity: .65; }
          .hand .uno-card::before { width: 50px; height: 78px; }
          .hand .uno-card span { font-size: 23px; }
          .controls { display: flex; flex-wrap: wrap; justify-content: center; gap: 10px; }
          .action { min-height: 42px; padding: 0 18px; border: 1px solid #e5e5dc; border-radius: 12px; color: #555d53; background: #fff; font: 400 13px "Kanit", sans-serif; cursor: pointer; }
          .action.primary { border-color: #344a3c; color: #fff; background: #344a3c; }
          .action:disabled { color: #a7aaa2; background: #f4f4f0; cursor: not-allowed; }
          .rules { color: #92978d; font-size: 12px; line-height: 1.7; text-align: center; }
          .online-room { display: grid; grid-template-columns: 1fr auto; gap: 7px; padding: 12px; border: 1px solid #e8e6de; border-radius: 13px; background: #fafaf7; }
          .online-room h2, .room-status { grid-column: 1/-1; }
          .online-room h2 { margin: 0 0 2px; color: #343c34; font-size: 14px; font-weight: 500; }
          .room-input { min-width: 0; width: 100%; padding: 0 10px; border: 1px solid #e5e5dc; border-radius: 10px; font: 400 13px "Kanit",sans-serif; text-transform: uppercase; }
          .room-name { grid-column: 1/-1; min-height: 36px; padding: 0 10px; border: 1px solid #e5e5dc; border-radius: 10px; font: 400 13px "Kanit",sans-serif; }
          .room-button { min-height: 38px; padding: 0 10px; border: 1px solid #e5e5dc; border-radius: 10px; color: #405744; background: #fff; font: 400 12px "Kanit",sans-serif; cursor: pointer; }
          .room-status { min-height: 18px; color: #858b7f; font-size: 11px; }
          .leaderboard { display: grid; gap: 7px; }
          .leaderboard h2 { margin: 0; color: #343c34; font-size: 14px; font-weight: 500; text-align: center; }
          .leaderboard-list { display: flex; flex-wrap: wrap; justify-content: center; gap: 6px; }
          .rank-row { display: flex; gap: 8px; padding: 5px 9px; border-radius: 99px; color: #596157; background: #f0f1eb; font-size: 12px; }
          .rank-empty { color: #92978d; font-size: 12px; }
          .color-picker { position: fixed; z-index: 5; inset: 0; display: grid; place-items: center; padding: 20px; background: rgba(27,35,29,.48); }
          .color-picker[hidden] { display: none; }
          .color-dialog { width: min(100%, 330px); padding: 22px; border-radius: 18px; background: #fff; text-align: center; }
          .color-dialog h2 { margin: 0 0 16px; font-size: 17px; font-weight: 500; }
          .colors { display: flex; justify-content: center; gap: 12px; }
          .color-choice { width: 52px; height: 52px; border: 3px solid #fff; border-radius: 50%; box-shadow: 0 2px 8px #0003; cursor: pointer; }
          .color-choice:hover { outline: 3px solid #ddd; }
          @media (max-width: 520px) {
            body { padding: 20px 10px 30px; }
            header { align-items: flex-start; }
            .nav-links { flex-direction: column; gap: 5px; text-align: right; }
            .table { gap: 12px; padding: 14px 10px; }
            .pile-card { width: 68px; height: 102px; }
            .center-area { min-height: 120px; }
            .hand { justify-content: flex-start; min-height: 125px; }
            .hand .uno-card { flex-basis: 68px; width: 68px; height: 100px; }
          }
          @media (prefers-reduced-motion: reduce) { *,*::before,*::after { transition-duration:.01ms!important; } }
        </style>
      </head>
      <body>
        <main class="app">
          <header>
            <div class="brand">
              <div class="brand-mark" aria-hidden="true">UNO</div>
              <div><h1>UNO</h1><p class="tagline">ไพ่ใบเดียวก็พลิกเกมได้!</p></div>
            </div>
            <nav class="nav-links" aria-label="เกมอื่น">
              <a href="/">← หมากรุก</a>
              <a href="/makhos">หมากฮอสไทย →</a>
              <a href="/werewolf">Werewolf →</a>
            </nav>
          </header>
          <section class="table" aria-label="โต๊ะเกม UNO">
            <div class="player-area" id="opponent-area">
              <div class="player-label"><strong>คู่แข่ง AI</strong><span class="count" id="opponent-count">7 ใบ</span></div>
              <div class="opponent-hand" id="opponent-hand" aria-label="ไพ่ในมือ AI"></div>
            </div>
            <div class="center-area">
              <div class="pile">
                <button class="pile-card" id="draw-pile" type="button" aria-label="จั่วไพ่">UNO</button>
                <span>กองจั่ว</span>
              </div>
              <div class="pile">
                <div class="uno-card red" id="top-card" aria-label="ไพ่ใบบนสุด"><span>5</span></div>
                <span>ไพ่ใบบนสุด</span>
              </div>
            </div>
            <div class="direction" id="direction">ทิศทางการเล่น: ตามเข็มนาฬิกา</div>
            <div class="message" id="message" role="status" aria-live="polite"></div>
            <section class="online-room" aria-label="เล่นออนไลน์กับเพื่อน">
              <h2>เล่นออนไลน์ข้ามเครื่อง</h2>
              <input class="room-name" id="player-name" maxlength="32" placeholder="ชื่อผู้เล่น" aria-label="ชื่อผู้เล่น">
              <input class="room-input" id="room-code" maxlength="6" placeholder="รหัสห้อง" aria-label="รหัสห้อง">
              <button class="room-button" id="join-room" type="button">เข้าร่วม</button>
              <button class="room-button" id="create-room" type="button">สร้างห้องใหม่</button>
              <button class="room-button" id="copy-room" type="button" disabled>คัดลอกรหัส</button>
              <span class="room-status" id="room-status" role="status" aria-live="polite">สร้างห้องแล้วส่งรหัสให้เพื่อน</span>
            </section>
            <div class="hand-area" id="player-area">
              <div class="hand-heading"><span>ไพ่ของคุณ</span><small id="player-count">7 ใบ</small></div>
              <div class="hand" id="player-hand" aria-label="ไพ่ในมือของคุณ"></div>
            </div>
            <div class="controls">
              <button class="action primary" id="draw-button" type="button">＋ จั่วไพ่</button>
              <button class="action" id="pass-button" type="button" disabled>ผ่านตา</button>
              <button class="action" id="new-game" type="button">↻ เริ่มเกมใหม่</button>
            </div>
            <section class="leaderboard" aria-label="อันดับผู้เล่น">
              <h2>🏆 อันดับผู้ชนะ UNO</h2>
              <div class="leaderboard-list" id="leaderboard"></div>
            </section>
            <div class="rules">ลงไพ่ให้ตรงสีหรือตัวเลข · ไพ่ข้ามตา, กลับทิศ, +2 และ Wild เปลี่ยนสี · หากไม่มีไพ่ที่ลงได้ให้จั่ว</div>
          </section>
        </main>
        <div class="color-picker" id="color-picker" hidden>
          <div class="color-dialog" role="dialog" aria-modal="true" aria-labelledby="color-title">
            <h2 id="color-title">เลือกสีถัดไป</h2>
            <div class="colors">
              <button class="color-choice red" data-color="red" aria-label="สีแดง"></button>
              <button class="color-choice blue" data-color="blue" aria-label="สีน้ำเงิน"></button>
              <button class="color-choice green" data-color="green" aria-label="สีเขียว"></button>
              <button class="color-choice yellow" data-color="yellow" aria-label="สีเหลือง"></button>
            </div>
          </div>
        </div>
        <script src="/game-controls.js"></script>
        <script>
          const colors = ["red", "blue", "green", "yellow"];
          const colorThai = { red: "แดง", blue: "น้ำเงิน", green: "เขียว", yellow: "เหลือง" };
          const playerHandElement = document.getElementById("player-hand");
          const opponentHandElement = document.getElementById("opponent-hand");
          const messageElement = document.getElementById("message");
          const colorPicker = document.getElementById("color-picker");
          let hands;
          let drawPile;
          let discardPile;
          let currentColor;
          let currentPlayer;
          let direction;
          let hasDrawn;
          let gameOver;
          let busy;
          let pendingWild;
          let roomSocket = null;
          let roomSeat = null;
          let roomOnline = [false, false];
          let roomReady = false;
          let matchId = crypto.randomUUID();
          let winnerSeat = null;
          let resultSent = false;
          let opponentName = "คู่แข่ง AI";
          const roomStatus = document.getElementById("room-status");
          const playerNameInput = document.getElementById("player-name");
          playerNameInput.value = localStorage.getItem("gamePlayerName") || "";

          function publishRoomState() {
            if (!roomSocket || roomSocket.readyState !== WebSocket.OPEN || mode !== "online") return;
            const canonicalHands = roomSeat === 0 ? hands : [hands[1], hands[0]];
            const canonicalTurn = currentPlayer === 0 ? roomSeat : 1 - roomSeat;
            const canonicalWinner = winnerSeat === null ? null : winnerSeat === 0
              ? roomSeat : 1 - roomSeat;
            roomSocket.send(JSON.stringify({
              type: "state",
              state: {
                match_id: matchId,
                hands: canonicalHands,
                draw_pile: drawPile,
                discard_pile: discardPile,
                current_color: currentColor,
                current_player: canonicalTurn,
                direction,
                has_drawn: hasDrawn,
                game_over: gameOver,
                winner: canonicalWinner,
                message: messageElement.textContent,
              },
            }));
          }

          function applyRoomState(state) {
            hands = roomSeat === 0 ? state.hands : [state.hands[1], state.hands[0]];
            drawPile = state.draw_pile;
            discardPile = state.discard_pile;
            currentColor = state.current_color;
            currentPlayer = state.current_player === roomSeat ? 0 : 1;
            direction = state.direction;
            hasDrawn = state.has_drawn;
            gameOver = state.game_over;
            winnerSeat = state.winner === null ? null : state.winner === roomSeat ? 0 : 1;
            matchId = state.match_id;
            messageElement.textContent = state.message || "";
            busy = false;
            resultSent = false;
          }

          function renderRankings(scores) {
            const list = document.getElementById("leaderboard");
            list.replaceChildren();
            if (!scores.length) {
              const empty = document.createElement("span");
              empty.className = "rank-empty";
              empty.textContent = "ชวนเพื่อนเล่นเพื่อเริ่มสะสมอันดับ";
              list.append(empty);
              return;
            }
            scores.forEach((score, index) => {
              const row = document.createElement("div");
              row.className = "rank-row";
              const name = document.createElement("span");
              name.textContent = (index + 1) + ". " + score.player_name;
              const wins = document.createElement("strong");
              wins.textContent = score.wins + " ชนะ";
              row.append(name, wins);
              list.append(row);
            });
          }

          async function refreshRankings() {
            const response = await fetch("/api/rankings/uno");
            if (!response.ok) throw new Error("โหลดอันดับไม่สำเร็จ");
            renderRankings((await response.json()).scores);
          }

          function reportWinner() {
            if (mode !== "online" || !gameOver || winnerSeat === null || resultSent ||
                !roomSocket || roomSocket.readyState !== WebSocket.OPEN) return;
            resultSent = true;
            const winner = winnerSeat === 0 ? roomSeat : 1 - roomSeat;
            roomSocket.send(JSON.stringify({ type: "result", match_id: matchId, winner }));
          }

          function enterRoom(code) {
            if (roomSocket) roomSocket.close();
            const roomCode = code.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 6);
            if (roomCode.length < 4) {
              roomStatus.textContent = "กรอกรหัสห้องอย่างน้อย 4 ตัว";
              return;
            }
            const name = playerNameInput.value.trim().slice(0, 32) || "ผู้เล่น";
            localStorage.setItem("gamePlayerName", name);
            let token = localStorage.getItem("playerToken");
            if (!token) {
              token = crypto.randomUUID();
              localStorage.setItem("playerToken", token);
            }
            const protocol = location.protocol === "https:" ? "wss:" : "ws:";
            roomSocket = new WebSocket(protocol + "//" + location.host + "/ws/uno/" + roomCode);
            roomStatus.textContent = "กำลังเชื่อมต่อห้อง " + roomCode + "…";
            document.getElementById("room-code").value = roomCode;
            roomSocket.addEventListener("open", () => roomSocket.send(JSON.stringify({ type: "join", token, name })));
            roomSocket.addEventListener("message", (event) => {
              const message = JSON.parse(event.data);
              if (message.type === "error") {
                roomStatus.textContent = message.message;
                return;
              }
              if (message.type === "joined") {
                roomSeat = message.seat;
                roomOnline = message.players;
                roomReady = roomOnline.every(Boolean);
                mode = "online";
                document.getElementById("copy-room").disabled = false;
                document.getElementById("create-room").disabled = true;
                opponentName = message.names[1 - roomSeat] || "เพื่อน";
                roomStatus.textContent = "ห้อง " + roomCode + " · คุณเล่นฝ่าย" + (roomSeat === 0 ? "ขาว" : "ดำ") +
                  (roomReady ? " · เพื่อนเชื่อมต่อแล้ว" : " · รอเพื่อนเข้าร่วม");
                if (message.state) applyRoomState(message.state);
                else {
                  matchId = crypto.randomUUID();
                  publishRoomState();
                }
                render();
                reportWinner();
              } else if (message.type === "presence") {
                roomOnline[message.seat] = message.online;
                roomReady = roomOnline.every(Boolean);
                if (message.online) opponentName = message.name || "เพื่อน";
                roomStatus.textContent = "ห้อง " + roomCode + (roomReady ? " · เพื่อนเชื่อมต่อแล้ว" : " · รอเพื่อนเชื่อมต่อ");
                render();
              } else if (message.type === "state" && message.state) {
                applyRoomState(message.state);
                render();
                reportWinner();
              } else if (message.type === "rankings") {
                renderRankings(message.scores);
              }
            });
            roomSocket.addEventListener("close", () => {
              roomReady = false;
              if (mode === "online") roomStatus.textContent = "การเชื่อมต่อห้องหลุด · สร้างหรือเข้าร่วมห้องอีกครั้ง";
              render();
            });
          }

          document.getElementById("create-room").addEventListener("click", () => {
            const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
            let code = "";
            for (let index = 0; index < 6; index++) code += alphabet[Math.floor(Math.random() * alphabet.length)];
            enterRoom(code);
          });
          document.getElementById("join-room").addEventListener("click", () => enterRoom(document.getElementById("room-code").value));
          document.getElementById("copy-room").addEventListener("click", async () => {
            await navigator.clipboard.writeText(document.getElementById("room-code").value);
            roomStatus.textContent = "คัดลอกรหัสห้องแล้ว ส่งให้เพื่อนได้เลย";
          });
          document.getElementById("room-code").addEventListener("keydown", (event) => {
            if (event.key === "Enter") enterRoom(event.currentTarget.value);
          });

          function makeDeck() {
            const deck = [];
            for (const color of colors) {
              deck.push({ color, value: "0" });
              for (let count = 0; count < 2; count++) {
                for (let value = 1; value <= 9; value++) deck.push({ color, value: String(value) });
                for (const value of ["skip", "reverse", "draw2"]) deck.push({ color, value });
              }
            }
            for (let count = 0; count < 4; count++) {
              deck.push({ color: "wild", value: "wild" }, { color: "wild", value: "wild4" });
            }
            for (let index = deck.length - 1; index > 0; index--) {
              const randomIndex = Math.floor(Math.random() * (index + 1));
              [deck[index], deck[randomIndex]] = [deck[randomIndex], deck[index]];
            }
            return deck;
          }

          function labelFor(card) {
            return ({ skip: "ข้าม", reverse: "กลับทิศ", draw2: "+2", wild: "เปลี่ยนสี", wild4: "+4" })[card.value] || card.value;
          }

          function cardClass(card) {
            return "uno-card " + (card.color === "wild" ? "black-card" : card.color);
          }

          function playable(card) {
            if (!card || gameOver || currentPlayer !== 0 || busy) return false;
            if (card.color === "wild") {
              if (card.value === "wild4" && hands[0].some((held) => held.color === currentColor)) return false;
              return true;
            }
            const top = discardPile[discardPile.length - 1];
            return card.color === currentColor || card.value === top.value;
          }

          function playableAfterDraw(card) {
            if (!card || gameOver || currentPlayer !== 0 || busy) return false;
            if (card.value === "wild4" && hands[0].some((held) => held !== card && held.color === currentColor)) return false;
            if (card.color === "wild") return true;
            return card.color === currentColor || card.value === discardPile[discardPile.length - 1].value;
          }

          function playableForAi(card) {
            if (card.value === "wild4" && hands[1].some((held) => held.color === currentColor)) return false;
            return card.color === "wild" || card.color === currentColor ||
              card.value === discardPile[discardPile.length - 1].value;
          }

          function drawCards(player, count) {
            for (let index = 0; index < count; index++) {
              if (!drawPile.length) {
                if (discardPile.length <= 1) return;
                const top = discardPile.pop();
                drawPile = discardPile;
                discardPile = [top];
                for (let i = drawPile.length - 1; i > 0; i--) {
                  const j = Math.floor(Math.random() * (i + 1));
                  [drawPile[i], drawPile[j]] = [drawPile[j], drawPile[i]];
                }
              }
              const card = drawPile.pop();
              if (card) hands[player].push(card);
            }
          }

          function advance(steps = 1) {
            currentPlayer = (currentPlayer + direction * steps + 2 * steps) % 2;
            hasDrawn = false;
          }

          function finishIfWon(player) {
            if (hands[player].length) return false;
            gameOver = true;
            winnerSeat = player;
            messageElement.textContent = player === 0 ? "UNO! คุณชนะแล้ว 🎉" : (mode === "online" ? "เพื่อน" : "AI") + " ลงไพ่หมดมือและชนะเกม";
            return true;
          }

          function playCard(player, index, chosenColor = null) {
            const card = hands[player][index];
            if (!card || gameOver) return;
            window.gameControls.playSound("move");
            hands[player].splice(index, 1);
            discardPile.push(card);
            currentColor = chosenColor || card.color;
            if (finishIfWon(player)) {
              render();
              publishRoomState();
              reportWinner();
              return;
            }

            if (card.value === "draw2" || card.value === "wild4") {
              const target = 1 - player;
              drawCards(target, card.value === "draw2" ? 2 : 4);
              currentPlayer = player;
              hasDrawn = false;
              messageElement.textContent = (target === 0 ? "คุณจั่ว " : (mode === "online" ? "เพื่อนจั่ว " : "AI จั่ว ")) +
                (card.value === "draw2" ? "2 ใบ" : "4 ใบ") +
                (card.value === "wild4" ? " · สี" + colorThai[currentColor] : "");
            } else if (card.value === "skip") {
              currentPlayer = player;
              hasDrawn = false;
              messageElement.textContent = (player === 0 ? (mode === "online" ? "เพื่อน" : "AI") : "คุณ") + " ถูกข้ามตา";
            } else if (card.value === "reverse") {
              direction *= -1;
              currentPlayer = player;
              hasDrawn = false;
              messageElement.textContent = "กลับทิศการเล่น · คุณได้เล่นต่อ";
            } else {
              advance();
              messageElement.textContent = player === 0 ? "คุณลง " + labelFor(card) : (mode === "online" ? "เพื่อนลง " : "AI ลง ") + labelFor(card);
            }
            render();
            publishRoomState();
            if (mode === "ai" && currentPlayer === 1 && !gameOver) scheduleAi();
          }

          function renderCard(card, index, disabled) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = cardClass(card);
            button.disabled = disabled;
            button.dataset.index = index;
            button.setAttribute("aria-label", (colorThai[card.color] || "Wild") + " " + labelFor(card));
            const text = document.createElement("span");
            text.textContent = labelFor(card);
            button.append(text);
            return button;
          }

          function render() {
            const top = discardPile[discardPile.length - 1];
            const topCard = document.getElementById("top-card");
            topCard.className = cardClass({ color: currentColor, value: top.value });
            topCard.replaceChildren();
            const topLabel = document.createElement("span");
            topLabel.textContent = labelFor(top);
            topCard.append(topLabel);
            topCard.setAttribute("aria-label", "ไพ่ " + colorThai[currentColor] + " " + labelFor(top));

            playerHandElement.replaceChildren();
            hands[0].forEach((card, index) => playerHandElement.append(renderCard(card, index, currentPlayer !== 0 || busy || gameOver || (mode === "online" && !roomReady) || !(hasDrawn ? playableAfterDraw(card) : playable(card)))));
            opponentHandElement.replaceChildren();
            hands[1].forEach((_, index) => {
              const back = document.createElement("span");
              back.className = "back-card";
              back.textContent = "UNO";
              back.setAttribute("aria-hidden", "true");
              opponentHandElement.append(back);
            });
            document.getElementById("player-count").textContent = hands[0].length + " ใบ";
            document.getElementById("opponent-count").textContent = hands[1].length + " ใบ";
            document.getElementById("opponent-area").querySelector("strong").textContent = mode === "online" ? opponentName : "คู่แข่ง AI";
            document.getElementById("opponent-area").classList.toggle("active", currentPlayer === 1 && !gameOver);
            document.getElementById("player-area").classList.toggle("active", currentPlayer === 0 && !gameOver);
            document.getElementById("direction").textContent = "สีปัจจุบัน: " + colorThai[currentColor] +
              " · ทิศทาง: " + (direction === 1 ? "ตามเข็มนาฬิกา" : "ทวนเข็มนาฬิกา");
            document.getElementById("draw-button").disabled = currentPlayer !== 0 || busy || gameOver || hasDrawn || (mode === "online" && !roomReady);
            document.getElementById("pass-button").disabled = currentPlayer !== 0 || busy || gameOver || !hasDrawn || (mode === "online" && !roomReady);
            document.getElementById("new-game").disabled = mode === "online" && roomSeat !== 0;
            window.gameControls.setTurn(
              "uno:" + matchId + ":" + mode + ":" + currentPlayer,
              currentPlayer === 0 ? (mode === "online" ? "คุณ" : "ผู้เล่น") : (mode === "online" ? "คู่แข่ง" : "AI"),
              !gameOver && (mode !== "online" || roomReady),
            );
          }

          function scheduleAi() {
            busy = true;
            render();
            window.setTimeout(playAiTurn, 700);
          }

          function playAiTurn() {
            if (mode !== "ai" || gameOver || currentPlayer !== 1) {
              busy = false;
              render();
              return;
            }
            const options = hands[1].map((card, index) => ({ card, index }))
              .filter(({ card }) => playableForAi(card));
            if (options.length) {
              const choice = options.find(({ card }) => card.value === "wild4") || options.find(({ card }) => card.value === "draw2") || options[Math.floor(Math.random() * options.length)];
              let chosenColor = null;
              if (choice.card.color === "wild") {
                const counts = Object.fromEntries(colors.map((color) => [color, hands[1].filter((card) => card.color === color).length]));
                chosenColor = colors.sort((a, b) => counts[b] - counts[a])[0];
              }
              busy = false;
              playCard(1, choice.index, chosenColor);
              return;
            }
            drawCards(1, 1);
            const drawnIndex = hands[1].length - 1;
            const drawn = hands[1][drawnIndex];
            const top = discardPile[discardPile.length - 1];
            if (playableForAi(drawn)) {
              let chosenColor = null;
              if (drawn.color === "wild") {
                const counts = Object.fromEntries(colors.map((color) => [color, hands[1].filter((card) => card.color === color).length]));
                chosenColor = colors.sort((a, b) => counts[b] - counts[a])[0];
              }
              busy = false;
              playCard(1, drawnIndex, chosenColor);
              return;
            }
            advance();
            busy = false;
            messageElement.textContent = "AI จั่วไพ่และผ่านตา";
            render();
          }

          playerHandElement.addEventListener("click", (event) => {
            const button = event.target.closest("[data-index]");
            if (!button || button.disabled) return;
            const index = Number(button.dataset.index);
            const card = hands[0][index];
            if (mode === "online" && !roomReady) return;
            if (!(hasDrawn ? playableAfterDraw(card) : playable(card))) return;
            if (card.color === "wild") {
              pendingWild = index;
              colorPicker.hidden = false;
              return;
            }
            playCard(0, index);
          });

          colorPicker.addEventListener("click", (event) => {
            const button = event.target.closest("[data-color]");
            if (!button || pendingWild === null) return;
            const index = pendingWild;
            pendingWild = null;
            colorPicker.hidden = true;
            playCard(0, index, button.dataset.color);
          });

          document.getElementById("draw-button").addEventListener("click", () => {
            if (currentPlayer !== 0 || busy || gameOver || hasDrawn || (mode === "online" && !roomReady)) return;
            window.gameControls.playSound("move");
            drawCards(0, 1);
            hasDrawn = true;
            const drawn = hands[0][hands[0].length - 1];
            const top = discardPile[discardPile.length - 1];
            if (drawn && (drawn.color === "wild" || drawn.color === currentColor || drawn.value === top.value)) {
              messageElement.textContent = "จั่วแล้ว ลงไพ่ที่เข้าคู่ได้หรือกดผ่านตา";
            } else {
              messageElement.textContent = "จั่วไพ่แล้ว · กดผ่านตาเพื่อจบตา";
            }
            publishRoomState();
            render();
          });

          document.getElementById("pass-button").addEventListener("click", () => {
            if (currentPlayer !== 0 || busy || gameOver || !hasDrawn || (mode === "online" && !roomReady)) return;
            advance();
            messageElement.textContent = "คุณผ่านตา";
            render();
            publishRoomState();
            if (mode === "ai" && currentPlayer === 1 && !gameOver) scheduleAi();
          });

          document.getElementById("new-game").addEventListener("click", () => {
            if (mode === "online" && roomSeat !== 0) return;
            const deck = makeDeck();
            hands = [deck.splice(0, 7), deck.splice(0, 7)];
            discardPile = [];
            let firstCard = deck.pop();
            while (firstCard && (firstCard.color === "wild" || !/^\d$/.test(firstCard.value))) {
              deck.unshift(firstCard);
              firstCard = deck.pop();
            }
            discardPile.push(firstCard);
            drawPile = deck;
            currentColor = firstCard.color;
            currentPlayer = 0;
            direction = 1;
            hasDrawn = false;
            gameOver = false;
            busy = false;
            pendingWild = null;
            winnerSeat = null;
            resultSent = false;
            matchId = crypto.randomUUID();
            colorPicker.hidden = true;
            messageElement.textContent = "เริ่มเกม! ตาของคุณ";
            render();
            publishRoomState();
          });

          document.getElementById("new-game").click();
          refreshRankings();
        </script>
      </body>
    </html>
    """


@app.get("/makhos", response_class=HTMLResponse)
async def makhos() -> str:
    return """
    <!DOCTYPE html>
    <html lang="th">
      <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <meta name="theme-color" content="#f5f4f0">
        <title>หมากฮอสไทย — เดินหมากให้เหนือชั้น</title>
        <link rel="preconnect" href="https://fonts.googleapis.com">
        <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
        <link href="https://fonts.googleapis.com/css2?family=Kanit:wght@300;400;500;600;700&display=swap" rel="stylesheet">
        <style>
          :root { font-family: "Kanit", sans-serif; color: #252b27; background: #f5f4f0; }
          * { box-sizing: border-box; }
          body {
            min-width: 320px;
            min-height: 100vh;
            margin: 0;
            padding: 32px 18px 44px;
            background:
              radial-gradient(ellipse at 4% 5%, rgba(216, 226, 205, .6), transparent 34%),
              radial-gradient(ellipse at 100% 100%, rgba(229, 218, 198, .55), transparent 32%),
              #f5f4f0;
          }
          .app { width: min(100%, 990px); margin: 0 auto; }
          header { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 22px; }
          .brand { display: flex; align-items: center; gap: 12px; }
          .brand-mark { display: grid; width: 46px; height: 46px; place-items: center; border-radius: 15px; color: #fff; background: #344a3c; font-size: 27px; }
          h1 { margin: 0; font-size: 22px; font-weight: 600; }
          .tagline { margin: 1px 0 0; color: #81867d; font-size: 13px; }
          .back-link { color: #53634f; font-size: 13px; text-decoration: none; }
          .layout { display: grid; grid-template-columns: minmax(0, 620px) minmax(250px, 1fr); align-items: start; gap: 20px; }
          .board-card, .panel { border: 1px solid #e8e6de; border-radius: 21px; background: rgba(255,255,255,.9); box-shadow: 0 14px 40px rgba(44,49,39,.07); }
          .board-card { padding: clamp(12px, 2.5vw, 22px); }
          .player { display: flex; align-items: center; gap: 10px; min-height: 40px; padding: 0 4px 11px; color: #596157; font-size: 14px; }
          .player.bottom { padding: 11px 4px 0; }
          .avatar { display: grid; width: 30px; height: 30px; place-items: center; border-radius: 50%; background: #eff0e9; font-size: 18px; }
          .turn-dot { width: 8px; height: 8px; margin-left: auto; border-radius: 50%; background: transparent; }
          .player.active .turn-dot { background: #73a16e; box-shadow: 0 0 0 4px #e6f0e2; }
          .board { display: grid; grid-template: repeat(8, minmax(0,1fr)) / repeat(8, minmax(0,1fr)); overflow: hidden; border: 5px solid #38493d; border-radius: 5px; aspect-ratio: 1; box-shadow: 0 8px 20px rgba(41,52,43,.14); }
          .square { position: relative; display: grid; min-width: 0; place-items: center; padding: 0; border: 0; font: 400 clamp(22px,6vw,52px) "Kanit",sans-serif; cursor: pointer; -webkit-tap-highlight-color: transparent; }
          .square.light { background: #eeeadc; }
          .square.dark { background: #789078; }
          .square.selected { background: #d3ca68; }
          .square.last-move { background: #c6d18b; }
          .square.target::after { position: absolute; width: 23%; height: 23%; border-radius: 50%; background: rgba(38,53,42,.35); content: ""; }
          .square.capture::after { position: absolute; inset: 5%; border: 5px solid rgba(151,59,49,.55); border-radius: 50%; content: ""; }
          .square:focus-visible { z-index: 1; outline: 3px solid #e5a945; outline-offset: -3px; }
          .piece { position: relative; z-index: 1; display: grid; width: 76%; height: 76%; place-items: center; border-radius: 50%; box-shadow: inset 0 3px 4px rgba(255,255,255,.3), 0 3px 5px rgba(0,0,0,.24); }
          .piece.white { border: 2px solid #aeb8a1; color: #405344; background: linear-gradient(145deg,#fffef7,#dce2d2); }
          .piece.black { border: 2px solid #25372d; color: #f1eee0; background: linear-gradient(145deg,#536b58,#2e4235); }
          .piece.king { border: 3px double #c49a46; }
          .coordinates { position: absolute; z-index: 2; top: 3px; left: 4px; color: rgba(36,53,41,.68); font: 600 10px/1 "Kanit",sans-serif; pointer-events: none; }
          .square.dark .coordinates { color: rgba(255,255,255,.78); }
          .panel { padding: 19px; }
          .section-title { margin: 0 0 10px; color: #343c34; font-size: 15px; font-weight: 500; }
          .mode-options { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
          .mode-button, .action { min-height: 42px; border: 1px solid #e5e5dc; border-radius: 12px; color: #555d53; background: #fff; font: 400 13px "Kanit",sans-serif; cursor: pointer; }
          .mode-button { padding: 7px 8px; }
          .mode-button[aria-pressed="true"] { border-color: #506b55; color: #344a3c; background: #edf2eb; font-weight: 500; }
          .status-box { display: flex; align-items: flex-start; gap: 10px; margin: 20px 0 15px; padding: 13px; border-radius: 13px; background: #f4f5ef; }
          .status-icon { font-size: 18px; line-height: 1.4; }
          .status-text { color: #4e574d; font-size: 13px; line-height: 1.6; }
          .status-text strong { display: block; color: #303a31; font-size: 14px; font-weight: 500; }
          .online-room { display: grid; grid-template-columns: 1fr auto; gap: 7px; margin: 15px 0; padding: 11px; border: 1px solid #e8e6de; border-radius: 12px; background: #fafaf7; }
          .online-room h2, .room-status { grid-column: 1/-1; }
          .online-room h2 { margin: 0 0 2px; color: #343c34; font-size: 14px; font-weight: 500; }
          .room-input { min-width: 0; width: 100%; padding: 0 9px; border: 1px solid #e5e5dc; border-radius: 9px; font: 400 12px "Kanit",sans-serif; text-transform: uppercase; }
          .room-name { grid-column: 1/-1; min-height: 34px; padding: 0 9px; border: 1px solid #e5e5dc; border-radius: 9px; font: 400 12px "Kanit",sans-serif; }
          .room-button { min-height: 36px; padding: 0 9px; border: 1px solid #e5e5dc; border-radius: 9px; color: #405744; background: #fff; font: 400 11px "Kanit",sans-serif; cursor: pointer; }
          .room-status { min-height: 16px; color: #858b7f; font-size: 10px; }
          .leaderboard { margin-top: 16px; }
          .leaderboard-list { display: grid; gap: 4px; max-height: 120px; overflow-y: auto; }
          .rank-row { display: flex; justify-content: space-between; gap: 8px; padding: 5px 7px; border-radius: 8px; color: #596157; background: #f7f7f3; font-size: 12px; }
          .rank-empty { color: #92978d; font-size: 12px; }
          .actions { display: grid; grid-template-columns: 1fr 1fr; gap: 9px; }
          .action { display: flex; align-items: center; justify-content: center; padding: 0 8px; }
          .action.primary { border-color: #344a3c; color: #fff; background: #344a3c; }
          .action:disabled { color: #b0b2aa; cursor: not-allowed; }
          .move-heading { display: flex; align-items: baseline; justify-content: space-between; margin: 19px 0 8px; }
          .move-heading .section-title { margin: 0; }
          .move-count { color: #969a91; font-size: 12px; }
          .moves { display: grid; grid-template-columns: repeat(2,1fr); gap: 2px 6px; max-height: 170px; overflow-y: auto; padding: 2px 4px 2px 0; }
          .move-row { display: flex; gap: 7px; padding: 4px 5px; color: #565e54; font-size: 12px; }
          .move-number { color: #a0a49b; }
          .empty-moves { grid-column: 1/-1; padding: 8px 2px; color: #969a91; font-size: 12px; }
          .footnote { margin: 12px 0 0; color: #92978d; font-size: 12px; line-height: 1.7; }
          @media (max-width:760px) {
            body { padding: 22px 14px 34px; }
            .layout { grid-template-columns: minmax(0,1fr); gap: 14px; }
            .panel { display: grid; grid-template-columns: 1fr 1fr; gap: 0 16px; }
            .panel > * { grid-column: 1/-1; }
            .moves { max-height: 135px; }
          }
          @media (max-width:420px) {
            body { padding-right: 10px; padding-left: 10px; }
            .board-card { padding: 9px; }
            .square { font-size: clamp(22px,9vw,38px); }
            .panel { padding: 15px; }
          }
          @media (prefers-reduced-motion: reduce) { *,*::before,*::after { transition-duration:.01ms!important; } }
        </style>
      </head>
      <body>
        <main class="app">
          <header>
            <div class="brand">
              <div class="brand-mark" aria-hidden="true">ฮ</div>
              <div><h1>หมากฮอสไทย</h1><p class="tagline">คิดล่วงหน้า วางแผนทุกจังหวะ</p></div>
            </div>
            <a class="back-link" href="/">← หมากรุก</a>
            <a class="back-link" href="/uno">เล่น UNO →</a>
            <a class="back-link" href="/werewolf">Werewolf →</a>
          </header>
          <div class="layout">
            <section class="board-card" aria-label="กระดานหมากฮอสไทย">
              <div class="player" id="black-player"><span class="avatar" aria-hidden="true">●</span><span id="black-name">ฝ่ายดำ</span><span class="turn-dot"></span></div>
              <div class="board" id="board" role="group" aria-label="กระดานหมากฮอส 8 คูณ 8"></div>
              <div class="player bottom active" id="white-player"><span class="avatar" aria-hidden="true">○</span><span id="white-name">ฝ่ายขาว</span><span class="turn-dot"></span></div>
            </section>
            <aside class="panel" aria-label="ตัวเลือกเกม">
              <h2 class="section-title">เลือกโหมดการเล่น</h2>
              <div class="mode-options">
                <button class="mode-button" id="local-mode" type="button" aria-pressed="true">○&nbsp; เล่น 2 คน</button>
                <button class="mode-button" id="ai-mode" type="button" aria-pressed="false">●&nbsp; เล่นกับ AI</button>
              </div>
              <section class="online-room" aria-label="เล่นออนไลน์กับเพื่อน">
                <h2>เล่นออนไลน์ข้ามเครื่อง</h2>
                <input class="room-name" id="player-name" maxlength="32" placeholder="ชื่อผู้เล่น" aria-label="ชื่อผู้เล่น">
                <input class="room-input" id="room-code" maxlength="6" placeholder="รหัสห้อง" aria-label="รหัสห้อง">
                <button class="room-button" id="join-room" type="button">เข้าร่วม</button>
                <button class="room-button" id="create-room" type="button">สร้างห้องใหม่</button>
                <button class="room-button" id="copy-room" type="button" disabled>คัดลอกรหัส</button>
                <span class="room-status" id="room-status" role="status" aria-live="polite">สร้างห้องแล้วส่งรหัสให้เพื่อน</span>
              </section>
              <div class="status-box" role="status" aria-live="polite">
                <span class="status-icon" id="status-icon" aria-hidden="true">●</span>
                <div class="status-text" id="status-text"></div>
              </div>
              <div class="actions">
                <button class="action primary" id="new-game" type="button">↻&nbsp; เริ่มเกมใหม่</button>
                <button class="action" id="undo" type="button" disabled>↶&nbsp; ย้อนกลับ</button>
              </div>
              <div class="move-heading"><h2 class="section-title">ประวัติการเดิน</h2><span class="move-count" id="move-count">0 ตา</span></div>
              <div class="moves" id="moves" aria-label="ประวัติการเดิน"></div>
              <section class="leaderboard" aria-label="อันดับผู้เล่น"><h2 class="section-title">🏆 อันดับผู้ชนะหมากฮอส</h2><div class="leaderboard-list" id="leaderboard"></div></section>
              <p class="footnote">คลิกหมากแล้วเลือกช่องที่มีจุด การกินบังคับ และถ้ากินต่อได้ต้องกินต่อให้ครบ หมากที่ถึงฝั่งตรงข้ามจะเป็นฮอสและเดินทแยงได้ไกล</p>
            </aside>
          </div>
        </main>
        <script src="/game-controls.js"></script>
        <script>
          const boardElement = document.getElementById("board");
          const movesElement = document.getElementById("moves");
          const statusText = document.getElementById("status-text");
          const statusIcon = document.getElementById("status-icon");
          const directions = [[-1, -1], [-1, 1], [1, -1], [1, 1]];
          let board = newBoard();
          let turn = "w";
          let mode = "local";
          let selected = null;
          let legalMoves = [];
          let selectedMoves = [];
          let stepIndex = 0;
          let turnStart = null;
          let performedSteps = [];
          let lastMove = null;
          let history = [];
          let thinking = false;
          let roomSocket = null;
          let roomSeat = null;
          let roomOnline = [false, false];
          let roomReady = false;
          let matchId = crypto.randomUUID();
          let resultSent = false;
          const roomStatus = document.getElementById("room-status");
          const playerNameInput = document.getElementById("player-name");
          playerNameInput.value = localStorage.getItem("gamePlayerName") || "";

          function publishRoomState() {
            if (!roomSocket || roomSocket.readyState !== WebSocket.OPEN || mode !== "online") return;
            const winnerColor = isFinished() ? (turn === "w" ? "b" : "w") : null;
            roomSocket.send(JSON.stringify({
              type: "state",
              state: {
                match_id: matchId,
                board,
                turn,
                history,
                lastMove,
                game_over: winnerColor !== null,
                winner: winnerColor === null ? null : winnerColor === "w" ? 0 : 1,
              },
            }));
          }

          function renderRankings(scores) {
            const list = document.getElementById("leaderboard");
            list.replaceChildren();
            if (!scores.length) {
              const empty = document.createElement("span");
              empty.className = "rank-empty";
              empty.textContent = "ชวนเพื่อนเล่นเพื่อเริ่มสะสมอันดับ";
              list.append(empty);
              return;
            }
            scores.forEach((score, index) => {
              const row = document.createElement("div");
              row.className = "rank-row";
              const player = document.createElement("span");
              player.textContent = (index + 1) + ". " + score.player_name;
              const wins = document.createElement("strong");
              wins.textContent = score.wins + " ชนะ";
              row.append(player, wins);
              list.append(row);
            });
          }

          async function refreshRankings() {
            const response = await fetch("/api/rankings/makhos");
            if (!response.ok) throw new Error("โหลดอันดับไม่สำเร็จ");
            renderRankings((await response.json()).scores);
          }

          function reportWinner() {
            if (mode !== "online" || resultSent || !roomSocket || roomSocket.readyState !== WebSocket.OPEN || !isFinished()) return;
            resultSent = true;
            const winnerColor = turn === "w" ? "b" : "w";
            roomSocket.send(JSON.stringify({
              type: "result",
              match_id: matchId,
              winner: winnerColor === "w" ? 0 : 1,
            }));
          }

          function enterRoom(code) {
            if (roomSocket) roomSocket.close();
            const roomCode = code.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 6);
            if (roomCode.length < 4) {
              roomStatus.textContent = "กรอกรหัสห้องอย่างน้อย 4 ตัว";
              return;
            }
            const name = playerNameInput.value.trim().slice(0, 32) || "ผู้เล่น";
            localStorage.setItem("gamePlayerName", name);
            let token = localStorage.getItem("playerToken");
            if (!token) {
              token = crypto.randomUUID();
              localStorage.setItem("playerToken", token);
            }
            const protocol = location.protocol === "https:" ? "wss:" : "ws:";
            roomSocket = new WebSocket(protocol + "//" + location.host + "/ws/makhos/" + roomCode);
            roomStatus.textContent = "กำลังเชื่อมต่อห้อง " + roomCode + "…";
            document.getElementById("room-code").value = roomCode;
            roomSocket.addEventListener("open", () => roomSocket.send(JSON.stringify({ type: "join", token, name })));
            roomSocket.addEventListener("message", (event) => {
              const message = JSON.parse(event.data);
              if (message.type === "error") {
                roomStatus.textContent = message.message;
                return;
              }
              if (message.type === "joined") {
                roomSeat = message.seat;
                roomOnline = message.players;
                roomReady = roomOnline.every(Boolean);
                mode = "online";
                document.getElementById("local-mode").setAttribute("aria-pressed", "false");
                document.getElementById("ai-mode").setAttribute("aria-pressed", "false");
                document.getElementById("copy-room").disabled = false;
                document.getElementById("create-room").disabled = true;
                roomStatus.textContent = "ห้อง " + roomCode + " · คุณเล่นฝ่าย" + (roomSeat === 0 ? "ขาว" : "ดำ") + (roomReady ? " · เพื่อนเชื่อมต่อแล้ว" : " · รอเพื่อนเข้าร่วม");
                if (message.state) {
                  board = message.state.board;
                  turn = message.state.turn;
                  history = message.state.history || [];
                  lastMove = message.state.lastMove;
                  matchId = message.state.match_id;
                } else {
                  matchId = crypto.randomUUID();
                  publishRoomState();
                }
                clearSelection();
                render();
                reportWinner();
              } else if (message.type === "presence") {
                roomOnline[message.seat] = message.online;
                roomReady = roomOnline.every(Boolean);
                roomStatus.textContent = "ห้อง " + roomCode + (roomReady ? " · เพื่อนเชื่อมต่อแล้ว" : " · รอเพื่อนเชื่อมต่อ");
                render();
              } else if (message.type === "state" && message.state) {
                board = message.state.board;
                turn = message.state.turn;
                history = message.state.history || [];
                lastMove = message.state.lastMove;
                matchId = message.state.match_id;
                resultSent = false;
                clearSelection();
                render();
                reportWinner();
              } else if (message.type === "rankings") {
                renderRankings(message.scores);
              }
            });
            roomSocket.addEventListener("close", () => {
              roomReady = false;
              if (mode === "online") roomStatus.textContent = "การเชื่อมต่อห้องหลุด · สร้างหรือเข้าร่วมห้องอีกครั้ง";
              render();
            });
          }

          document.getElementById("create-room").addEventListener("click", () => {
            const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
            let code = "";
            for (let index = 0; index < 6; index++) code += alphabet[Math.floor(Math.random() * alphabet.length)];
            enterRoom(code);
          });
          document.getElementById("join-room").addEventListener("click", () => enterRoom(document.getElementById("room-code").value));
          document.getElementById("copy-room").addEventListener("click", async () => {
            await navigator.clipboard.writeText(document.getElementById("room-code").value);
            roomStatus.textContent = "คัดลอกรหัสห้องแล้ว ส่งให้เพื่อนได้เลย";
          });
          document.getElementById("room-code").addEventListener("keydown", (event) => {
            if (event.key === "Enter") enterRoom(event.currentTarget.value);
          });

          function newBoard() {
            const position = Array.from({ length: 8 }, () => Array(8).fill(null));
            for (let row = 0; row < 2; row++) {
              for (let col = 0; col < 8; col++) {
                if ((row + col) % 2 === 1) position[row][col] = { color: "b", king: false };
              }
            }
            for (let row = 6; row < 8; row++) {
              for (let col = 0; col < 8; col++) {
                if ((row + col) % 2 === 1) position[row][col] = { color: "w", king: false };
              }
            }
            return position;
          }

          function cloneBoard(position) {
            return position.map((rank) => rank.map((piece) => piece ? { ...piece } : null));
          }

          function inside(row, col) {
            return row >= 0 && row < 8 && col >= 0 && col < 8;
          }

          function squareName(square) {
            return String.fromCharCode(97 + square.col) + (8 - square.row);
          }

          function captureOptions(position, row, col, piece) {
            const options = [];
            const captureDirections = piece.king
              ? directions
              : directions.filter(([dr]) => dr === (piece.color === "w" ? -1 : 1));
            for (const [dr, dc] of captureDirections) {
              let r = row + dr;
              let c = col + dc;
              if (!piece.king) {
                const landingRow = row + 2 * dr;
                const landingCol = col + 2 * dc;
                if (inside(landingRow, landingCol) && position[r][c] &&
                    position[r][c].color !== piece.color && !position[landingRow][landingCol]) {
                  options.push({
                    to: { row: landingRow, col: landingCol },
                    capture: { row: r, col: c },
                  });
                }
                continue;
              }
              while (inside(r, c) && !position[r][c]) {
                r += dr;
                c += dc;
              }
              if (!inside(r, c) || position[r][c].color === piece.color) continue;
              const captured = { row: r, col: c };
              r += dr;
              c += dc;
              if (inside(r, c) && !position[r][c]) {
                options.push({ to: { row: r, col: c }, capture: captured });
              }
            }
            return options;
          }

          function captureSequences(position, row, col, piece, from, steps) {
            const options = captureOptions(position, row, col, piece);
            if (!options.length) return steps.length ? [{ from, steps }] : [];
            const result = [];
            for (const option of options) {
              const next = cloneBoard(position);
              const moving = next[row][col];
              next[row][col] = null;
              next[option.capture.row][option.capture.col] = null;
              const promoted = !moving.king &&
                ((moving.color === "w" && option.to.row === 0) ||
                 (moving.color === "b" && option.to.row === 7));
              if (promoted) moving.king = true;
              next[option.to.row][option.to.col] = moving;
              const path = [...steps, option];
              if (promoted) result.push({ from, steps: path });
              else result.push(...captureSequences(next, option.to.row, option.to.col, moving, from, path));
            }
            return result;
          }

          function allMoves(side) {
            const captures = [];
            const regular = [];
            for (let row = 0; row < 8; row++) {
              for (let col = 0; col < 8; col++) {
                const piece = board[row][col];
                if (!piece || piece.color !== side) continue;
                const from = { row, col };
                captures.push(...captureSequences(board, row, col, piece, from, []));
                if (piece.king) {
                  for (const [dr, dc] of directions) {
                    let r = row + dr;
                    let c = col + dc;
                    while (inside(r, c) && !board[r][c]) {
                      regular.push({ from, steps: [{ to: { row: r, col: c }, capture: null }] });
                      r += dr;
                      c += dc;
                    }
                  }
                } else {
                  const dr = side === "w" ? -1 : 1;
                  for (const dc of [-1, 1]) {
                    const r = row + dr;
                    const c = col + dc;
                    if (inside(r, c) && !board[r][c]) {
                      regular.push({ from, steps: [{ to: { row: r, col: c }, capture: null }] });
                    }
                  }
                }
              }
            }
            return captures.length ? captures : regular;
          }

          function isFinished() {
            return !board.flat().some((piece) => piece && piece.color === turn) || allMoves(turn).length === 0;
          }

          function renderBoard() {
            boardElement.replaceChildren();
            for (let row = 0; row < 8; row++) {
              for (let col = 0; col < 8; col++) {
                const square = { row, col };
                const name = squareName(square);
                const piece = board[row][col];
                const button = document.createElement("button");
                button.type = "button";
                button.className = "square " + ((row + col) % 2 === 0 ? "light" : "dark");
                button.dataset.row = row;
                button.dataset.col = col;
                button.setAttribute("aria-label", name + (piece
                  ? (piece.color === "w" ? " หมากขาว" : " หมากดำ") + (piece.king ? " ฮอส" : "")
                  : " ช่องว่าง"));
                if (selected && selected.row === row && selected.col === col) button.classList.add("selected");
                if (lastMove && lastMove.steps.some((step) =>
                  (step.to.row === row && step.to.col === col) ||
                  (step.capture && step.capture.row === row && step.capture.col === col))) {
                  button.classList.add("last-move");
                }
                if (legalMoves.some((move) => move.steps[stepIndex].to.row === row && move.steps[stepIndex].to.col === col)) {
                  button.classList.add(piece ? "capture" : "target");
                }
                if (col === 0 || row === 7) {
                  const label = document.createElement("span");
                  label.className = "coordinates";
                  if (col === 0) label.textContent = String(8 - row);
                  else {
                    label.style.top = "auto";
                    label.style.right = "4px";
                    label.style.left = "auto";
                    label.style.bottom = "3px";
                    label.textContent = String.fromCharCode(97 + col);
                  }
                  button.append(label);
                }
                if (piece) {
                  const disc = document.createElement("span");
                  disc.className = "piece " + (piece.color === "w" ? "white" : "black") + (piece.king ? " king" : "");
                  disc.textContent = piece.king ? "ฮ" : "";
                  button.append(disc);
                }
                boardElement.append(button);
              }
            }
          }

          function renderStatus() {
            const finished = isFinished();
            let title;
            let detail;
            if (finished) {
              title = "จบเกม";
              detail = "ฝ่าย" + (turn === "w" ? "ดำ" : "ขาว") + "เป็นผู้ชนะ";
            } else if (mode === "online" && !roomReady) {
              title = "รอผู้เล่นอีกคน";
              detail = "ส่งรหัสห้องให้เพื่อนเพื่อเริ่มเล่น";
            } else if (thinking) {
              title = "AI กำลังคิด...";
              detail = "รอสักครู่ แล้วตาของคุณจะมาถึง";
            } else {
              title = "ตาของฝ่าย" + (turn === "w" ? "ขาว" : "ดำ");
              detail = stepIndex > 0 ? "กินต่อให้ครบก่อนจบตา"
                : legalMoves.some((move) => move.steps[0].capture) ? "มีหมากที่ต้องกิน"
                : "เลือกหมากเพื่อเดิน";
            }
            statusIcon.textContent = finished ? "✓" : thinking ? "…" : turn === "w" ? "○" : "●";
            statusText.replaceChildren();
            const heading = document.createElement("strong");
            heading.textContent = title;
            const description = document.createElement("span");
            description.textContent = detail;
            statusText.append(heading, description);
          }

          function renderMoves() {
            movesElement.replaceChildren();
            document.getElementById("move-count").textContent = history.length + " ตา";
            if (!history.length) {
              const empty = document.createElement("span");
              empty.className = "empty-moves";
              empty.textContent = "ยังไม่มีการเดิน";
              movesElement.append(empty);
              return;
            }
            history.forEach((entry, index) => {
              const row = document.createElement("div");
              row.className = "move-row";
              const number = document.createElement("span");
              number.className = "move-number";
              number.textContent = (index + 1) + ".";
              const notation = document.createElement("span");
              notation.textContent = (entry.color === "w" ? "ขาว " : "ดำ ") + entry.notation;
              row.append(number, notation);
              movesElement.append(row);
            });
            movesElement.scrollTop = movesElement.scrollHeight;
          }

          function renderPlayers() {
            document.getElementById("white-player").classList.toggle("active", turn === "w" && !isFinished());
            document.getElementById("black-player").classList.toggle("active", turn === "b" && !isFinished());
            document.getElementById("white-name").textContent = mode === "ai" ? "คุณ · ฝ่ายขาว" : mode === "online" ? (roomSeat === 0 ? "คุณ · ฝ่ายขาว" : "เพื่อน · ฝ่ายขาว") : "ฝ่ายขาว";
            document.getElementById("black-name").textContent = mode === "ai" ? "AI · ฝ่ายดำ" : mode === "online" ? (roomSeat === 1 ? "คุณ · ฝ่ายดำ" : "เพื่อน · ฝ่ายดำ") : "ฝ่ายดำ";
            document.getElementById("undo").disabled = !history.length || thinking || mode === "online";
          }

          function render() {
            legalMoves = selected ? legalMoves : [];
            renderBoard();
            renderStatus();
            renderMoves();
            renderPlayers();
            window.gameControls.setTurn(
              "makhos:" + matchId + ":" + mode + ":" + turn,
              turn === "w" ? "ฝ่ายขาว" : "ฝ่ายดำ",
              !isFinished() && (mode !== "online" || roomReady),
            );
          }

          function applyStep(from, step) {
            const piece = board[from.row][from.col];
            board[from.row][from.col] = null;
            if (step.capture) board[step.capture.row][step.capture.col] = null;
            const promoted = !piece.king &&
              ((piece.color === "w" && step.to.row === 0) ||
               (piece.color === "b" && step.to.row === 7));
            if (promoted) piece.king = true;
            board[step.to.row][step.to.col] = piece;
            return promoted;
          }

          function clearSelection() {
            selected = null;
            legalMoves = [];
            selectedMoves = [];
            stepIndex = 0;
            turnStart = null;
            performedSteps = [];
          }

          function finishTurn(from, steps, previousBoard, previousLastMove) {
            window.gameControls.playSound("move");
            const notation = steps.map((step) => squareName(step.to))
              .join(steps.some((step) => step.capture) ? " × " : " – ");
            history.push({
              board: previousBoard,
              turn,
              lastMove: previousLastMove,
              color: turn,
              notation,
            });
            lastMove = { from, steps };
            turn = turn === "w" ? "b" : "w";
            clearSelection();
            render();
            publishRoomState();
            reportWinner();
            if (mode === "ai" && turn === "b" && !isFinished()) {
              thinking = true;
              render();
              window.setTimeout(playAiTurn, 250);
            }
          }

          function playMove(move) {
            const previousBoard = cloneBoard(board);
            const previousLastMove = lastMove;
            let from = { ...move.from };
            for (const step of move.steps) {
              applyStep(from, step);
              from = { ...step.to };
            }
            finishTurn(move.from, move.steps, previousBoard, previousLastMove);
          }

          function handleSquare(row, col) {
            if (thinking || isFinished() || (mode === "ai" && turn === "b")) return;
            if (mode === "online" && (!roomReady || (turn === "w" ? 0 : 1) !== roomSeat)) return;
            const destination = { row, col };
            if (selected) {
              const matching = legalMoves.filter((move) => {
                const step = move.steps[stepIndex];
                return step && step.to.row === row && step.to.col === col;
              });
              if (matching.length) {
                const step = matching[0].steps[stepIndex];
                const promoted = applyStep(selected, step);
                performedSteps.push(step);
                const continues = matching.some((move) => move.steps.length > stepIndex + 1);
                if (continues && !promoted) {
                  selected = destination;
                  legalMoves = matching;
                  stepIndex++;
                  render();
                  return;
                }
                finishTurn(turnStart.from, performedSteps, turnStart.board, turnStart.lastMove);
                return;
              }
              if (stepIndex > 0) return;
            }

            const piece = board[row][col];
            if (piece && piece.color === turn) {
              selected = destination;
              selectedMoves = allMoves(turn).filter((move) => move.from.row === row && move.from.col === col);
              legalMoves = selectedMoves;
              stepIndex = 0;
              turnStart = { from: destination, board: cloneBoard(board), lastMove };
              performedSteps = [];
            } else {
              clearSelection();
            }
            render();
          }

          function chooseAiMove() {
            const moves = allMoves("b");
            let bestScore = -Infinity;
            let bestMoves = [];
            for (const move of moves) {
              const captures = move.steps.reduce((sum, step) => {
                const piece = step.capture && board[step.capture.row][step.capture.col];
                return sum + (piece ? (piece.king ? 3 : 1) : 0);
              }, 0);
              const promotes = move.steps.some((step) => step.to.row === 7);
              const score = captures * 10 + (promotes ? 4 : 0) + Math.random();
              if (score > bestScore) {
                bestScore = score;
                bestMoves = [move];
              } else if (score === bestScore) {
                bestMoves.push(move);
              }
            }
            return bestMoves[Math.floor(Math.random() * bestMoves.length)];
          }

          function playAiTurn() {
            if (mode !== "ai") {
              thinking = false;
              render();
              return;
            }
            const move = chooseAiMove();
            thinking = false;
            if (move) playMove(move);
            else render();
          }

          boardElement.addEventListener("click", (event) => {
            const square = event.target.closest("[data-row]");
            if (square) handleSquare(Number(square.dataset.row), Number(square.dataset.col));
          });

          document.getElementById("local-mode").addEventListener("click", () => {
            if (roomSocket) roomSocket.close();
            roomSocket = null;
            roomReady = false;
            mode = "local";
            document.getElementById("local-mode").setAttribute("aria-pressed", "true");
            document.getElementById("ai-mode").setAttribute("aria-pressed", "false");
            render();
          });

          document.getElementById("ai-mode").addEventListener("click", () => {
            if (roomSocket) roomSocket.close();
            roomSocket = null;
            roomReady = false;
            mode = "ai";
            document.getElementById("local-mode").setAttribute("aria-pressed", "false");
            document.getElementById("ai-mode").setAttribute("aria-pressed", "true");
            if (turn === "b") document.getElementById("new-game").click();
            else render();
          });

          document.getElementById("new-game").addEventListener("click", () => {
            if (mode === "online" && roomSeat !== 0) return;
            board = newBoard();
            turn = "w";
            history = [];
            lastMove = null;
            thinking = false;
            matchId = crypto.randomUUID();
            resultSent = false;
            clearSelection();
            render();
            publishRoomState();
          });

          document.getElementById("undo").addEventListener("click", () => {
            if (thinking || !history.length || mode === "online") return;
            const undoOneTurn = () => {
              const previous = history.pop();
              board = previous.board;
              turn = previous.turn;
              lastMove = previous.lastMove;
            };
            undoOneTurn();
            if (mode === "ai" && turn === "b" && history.length) undoOneTurn();
            clearSelection();
            render();
          });

          render();
          refreshRankings();
        </script>
      </body>
    </html>
    """