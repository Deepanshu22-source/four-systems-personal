"""Optional, silent vertical storyboard, SRT validator, and scene/script exporter."""
import shutil, subprocess
from pathlib import Path


def _fmt_srt_time(total_seconds):
    total_ms = max(0, int(round(total_seconds * 1000)))
    hrs, rem = divmod(total_ms, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f'{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}'


def available_video_tools():
    return dict(
        ffmpeg=bool(shutil.which('ffmpeg')),
        manim=bool(shutil.which('manim')),
    )


def outputs(folder, obj, render, duration_sec=None):
    scenes = obj['scenes']
    if not scenes:
        raise ValueError('At least one scene is required.')
    total_dur = int(duration_sec or obj.get('duration_sec') or 30)
    total_dur = max(10, min(120, total_dur))
    beat_sec = total_dur / float(len(scenes))

    srt_lines = []
    scene_lines = []
    script_lines = []
    prev_end = 0.0
    for n, scene in enumerate(scenes):
        t0 = round(n * beat_sec, 3)
        t1 = round((n + 1) * beat_sec, 3)
        if not (t0 >= prev_end and t1 > t0):
            raise ValueError('Subtitle timestamps must be strictly increasing.')
        prev_end = t1
        srt_lines += [str(n + 1), f'{_fmt_srt_time(t0)} --> {_fmt_srt_time(t1)}', scene['voice'], '']
        scene_lines.append(f"Scene {n+1} ({t0:.1f}s-{t1:.1f}s) | Screen: {scene['screen']} | Visual: {scene['visual']}")
        script_lines.append(scene['voice'])

    (folder / 'subtitles.srt').write_text('\n'.join(srt_lines) + '\n', encoding='utf-8')
    (folder / 'scenes.txt').write_text('\n'.join(scene_lines) + '\n', encoding='utf-8')
    (folder / 'script.txt').write_text('\n'.join(script_lines) + '\n', encoding='utf-8')

    if not render:
        return
    if not shutil.which('ffmpeg'):
        raise ValueError('FFmpeg is not installed. Script and SRT were saved; install ffmpeg to render storyboard.mp4.')

    from PIL import Image, ImageDraw, ImageFont
    fonts = [
        '/System/Library/Fonts/Supplemental/Arial Bold.ttf',
        '/System/Library/Fonts/Helvetica.ttc',
        '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
    ]
    font_path = next((p for p in fonts if Path(p).exists()), None)
    small = ImageFont.truetype(font_path, 28) if font_path else ImageFont.load_default()
    accents = ['#c8f67c', '#ffc887', '#94e4dd', '#f9a785', '#f1e89a']

    for n, scene in enumerate(scenes):
        picture = Image.new('RGB', (720, 1280), '#082c30')
        draw = ImageDraw.Draw(picture)
        accent = accents[n % len(accents)]
        draw.text((60, 130), 'FOUR SYSTEMS   /   QUICK EXPLAINER', font=small, fill=accent)
        draw.text((60, 1020), f'0{n+1}   /   0{len(scenes)}', font=small, fill=accent)
        draw.line((60, 1090, 660, 1090), fill='#496664', width=5)
        bar_w = int(600 * (n + 1) / len(scenes))
        draw.line((60, 1090, 60 + bar_w, 1090), fill=accent, width=6)

        if font_path:
            for size in range(75, 14, -2):
                large = ImageFont.truetype(font_path, size)
                words = scene['screen'].split()
                text = [words[0]]
                for w in words[1:]:
                    if draw.textlength(text[-1] + ' ' + w, font=large) < 596:
                        text[-1] += ' ' + w
                    else:
                        text.append(w)
                if len(text) <= 5 and max(draw.textlength(s, font=large) for s in text) <= 600:
                    break
            else:
                raise ValueError('Use shorter words for the storyboard.')
            for j, s in enumerate(text):
                draw.text(
                    (60, 570 + (j - len(text) / 2) * (size + 14)),
                    s,
                    font=large,
                    fill=accent if j == len(text) - 1 else '#ffffff',
                )
        else:
            draw.text((60, 560), scene['screen'], font=small, fill='#ffffff')
        picture.save(folder / f'card-{n}.png')

    fps_in = f'{len(scenes)}/{total_dur}'
    fade_out_start = max(0.5, total_dur - 0.3)
    subprocess.run(
        [
            'ffmpeg', '-v', 'error', '-y', '-framerate', fps_in, '-i', str(folder / 'card-%d.png'),
            '-filter:v', f'fps=24,fade=in:d=0.2,fade=out:st={fade_out_start:.1f}:d=0.3',
            '-t', str(total_dur), '-an', '-pix_fmt', 'yuv420p',
            '-c:v', 'libx264', '-movflags', '+faststart', str(folder / 'storyboard.mp4'),
        ],
        check=True,
        timeout=120,
    )
