"""
coela_frames/ 의 프레임에 CoELA 스타일(Perception/Memory/Communication/Planning) 자막을 입혀
데모 mp4를 만든다. rounds.json(라운드별 로봇 행동/메시지/물체 상태)을 읽어서:
- 상단 바: 현재 라운드 시점의 물체별 상태 보드 (free/held/delivered)
- 하단 바: 이번 프레임의 행동 캡션 + 그 라운드에 로봇이 보낸 커뮤니케이션 메시지
"""
import os, re, json, glob, shutil, subprocess
from PIL import Image, ImageDraw, ImageFont

FFMPEG = shutil.which("ffmpeg") or os.path.expanduser("~/anaconda3/bin/ffmpeg")
FRAMES_DIR = "coela_frames"
ANNOT_DIR = os.path.join(FRAMES_DIR, "_annotated")
OUT_MP4 = "coela_demo.mp4"

IMG_SIZE = 720
TOP_BAR_H = 110
BOTTOM_BAR_H = 150
CANVAS_W = IMG_SIZE
CANVAS_H = TOP_BAR_H + IMG_SIZE + BOTTOM_BAR_H

BG = (18, 22, 34)
WHITE = (235, 237, 242)
GRAY = (120, 126, 140)
YELLOW = (255, 200, 60)
GREEN = (110, 210, 140)

FONT_DIR = "/usr/share/fonts/truetype/dejavu"
font_title = ImageFont.truetype(f"{FONT_DIR}/DejaVuSans-Bold.ttf", 20)
font_status = ImageFont.truetype(f"{FONT_DIR}/DejaVuSans-Bold.ttf", 22)
font_small = ImageFont.truetype(f"{FONT_DIR}/DejaVuSans.ttf", 18)
font_caption = ImageFont.truetype(f"{FONT_DIR}/DejaVuSans-Bold.ttf", 28)
font_msg = ImageFont.truetype(f"{FONT_DIR}/DejaVuSans.ttf", 22)

STATUS_COLOR = {"free": GRAY, "delivered": GREEN}

ACTION_CAPTION = {
    "goto": "moving to pick up {obj}",
    "pickup": "picks up {obj}",
    "gototable": "carrying {obj} to DiningTable",
    "put": "places {obj} on DiningTable  [OK]",
}
ACTION_DURATION = {"goto": 1.5, "pickup": 1.7, "gototable": 1.5, "put": 2.3}


def status_color(s):
    if s == "free" or s == "delivered":
        return STATUS_COLOR[s]
    return YELLOW  # held:Alice / held:Bob


def fit_one_line(draw, text, font, max_width):
    if draw.textbbox((0, 0), text, font=font)[2] <= max_width:
        return text
    while text and draw.textbbox((0, 0), text + "...", font=font)[2] > max_width:
        text = text[:-1]
    return text + "..."


def draw_top_bar(draw, round_no, status, phase):
    x, y = 20, 10
    if phase in ("init", "perceive"):
        draw.text((x, y), "CoELA-style 4-module loop (LLM: llama3)", font=font_title, fill=WHITE)
        draw.text((x, y + 28), "Perception phase — robots scanning the room...",
                   font=font_small, fill=GRAY)
        return
    header = "Task complete — final status:" if phase == "final" else f"Round {round_no} — object status:"
    draw.text((x, y), header, font=font_title, fill=WHITE)
    xx = x
    yy = y + 30
    for obj, s in status.items():
        label = f"{obj}[{s}]"
        draw.text((xx, yy), label, font=font_status, fill=status_color(s))
        xx += draw.textbbox((0, 0), label + "   ", font=font_status)[2]


def draw_bottom_bar(draw, action_line, message_line, y0):
    max_w = CANVAS_W - 40
    draw.text((20, y0 + 20), fit_one_line(draw, action_line, font_caption, max_w),
              font=font_caption, fill=WHITE)
    if message_line:
        draw.text((20, y0 + 62), fit_one_line(draw, message_line, font_msg, max_w),
                   font=font_msg, fill=YELLOW)


def build_frame(src_path, round_no, status, phase, action_line, message_line):
    img = Image.open(src_path).convert("RGB").resize((IMG_SIZE, IMG_SIZE), Image.LANCZOS)
    canvas = Image.new("RGB", (CANVAS_W, CANVAS_H), BG)
    canvas.paste(img, (0, TOP_BAR_H))
    draw = ImageDraw.Draw(canvas)
    draw_top_bar(draw, round_no, status, phase)
    draw_bottom_bar(draw, action_line, message_line, TOP_BAR_H + IMG_SIZE)
    return canvas


def initial_status(rounds):
    objs = set()
    for r in rounds:
        objs.update(r["object_status"].keys())
    return {o: "free" for o in sorted(objs)}


def main():
    with open(os.path.join(FRAMES_DIR, "rounds.json"), encoding="utf-8") as f:
        rounds = json.load(f)
    rounds_by_no = {r["round"]: r for r in rounds}
    final_status = rounds[-1]["object_status"] if rounds else {}

    shutil.rmtree(ANNOT_DIR, ignore_errors=True)
    os.makedirs(ANNOT_DIR)

    # 라운드/에이전트 실행 순서(Alice -> Bob)대로 실제 상태를 누적 재구성해
    # 각 프레임이 캡처된 "그 순간"의 정확한 물체 상태를 보여준다.
    running_status = initial_status(rounds)

    files = sorted(glob.glob(os.path.join(FRAMES_DIR, "*.png")))
    list_entries = []

    round_re = re.compile(r"^r(\d+)_(Alice|Bob)_(goto|pickup|gototable|put)_(\w+)$")

    for f in files:
        name = os.path.splitext(os.path.basename(f))[0]
        rest = name.split("_", 1)[1]  # drop leading frame counter

        m = round_re.match(rest)
        if rest == "init_topdown":
            phase, round_no = "init", None
            action_line, message_line, dur = "Task: deliver Pillow, Bowl, Vase to DiningTable", None, 2.0
            status_snapshot = dict(running_status)
        elif rest.endswith("_start"):
            phase, round_no = "perceive", None
            robot = rest.split("_")[0]
            action_line, message_line, dur = f"{robot}: scanning the room (Perception)", None, 1.8
            status_snapshot = dict(running_status)
        elif rest == "final_topdown":
            phase, round_no = "final", None
            action_line, message_line, dur = "All objects delivered to DiningTable. Task complete!", None, 3.5
            status_snapshot = final_status
        elif m:
            round_no, robot, action, obj = int(m.group(1)), m.group(2), m.group(3), m.group(4)
            phase = "exec"
            entry = rounds_by_no[round_no]["agents"][robot]
            if entry["success"] and action == "pickup":
                running_status[obj] = f"held:{robot}"
            elif entry["success"] and action == "put":
                running_status[obj] = "delivered"
            status_snapshot = dict(running_status)
            action_line = f"Round {round_no}: {robot} " + ACTION_CAPTION[action].format(obj=obj)
            msg = entry.get("message")
            message_line = f'{robot} says: "{msg}"' if msg else None
            dur = ACTION_DURATION[action]
        else:
            phase, round_no, action_line, message_line, dur = "exec", None, rest, None, 1.5
            status_snapshot = dict(running_status)

        frame = build_frame(f, round_no, status_snapshot, phase, action_line, message_line)
        out_path = os.path.join(ANNOT_DIR, os.path.basename(f))
        frame.save(out_path)
        list_entries.append((out_path, dur))
        print(f"annotated: {os.path.basename(f)} -> \"{action_line}\" ({dur}s)")

    list_file = os.path.join(ANNOT_DIR, "concat_list.txt")
    with open(list_file, "w") as lf:
        for path, dur in list_entries:
            lf.write(f"file '{os.path.abspath(path)}'\n")
            lf.write(f"duration {dur}\n")
        lf.write(f"file '{os.path.abspath(list_entries[-1][0])}'\n")

    subprocess.run([
        FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", list_file,
        "-vf", "format=yuv420p", "-r", "25", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        OUT_MP4,
    ], check=True)
    print(f"\n완료: {OUT_MP4} 생성됨")


if __name__ == "__main__":
    main()
