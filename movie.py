"""Optional, silent vertical storyboard. No provider or asset downloads."""
import subprocess
from pathlib import Path

def outputs(folder,obj,render):
    lines=[]
    for n,scene in enumerate(obj['scenes']):
        lines += [str(n+1), f"00:00:{6*n:02},000 --> 00:00:{6*(n+1):02},000",scene['voice'],'']
    (folder/'subtitles.srt').write_text('\n'.join(lines)+'\n')
    if not render: return
    from PIL import Image,ImageDraw,ImageFont
    fonts=['/System/Library/Fonts/Supplemental/Arial Bold.ttf','/System/Library/Fonts/Helvetica.ttc',
           '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf']
    font=next(path for path in fonts if Path(path).exists())
    small=ImageFont.truetype(font,28)
    frames=[]
    for n,scene in enumerate(obj['scenes']):
        picture=Image.new('RGB',(720,1280),'#082c30')
        draw=ImageDraw.Draw(picture)
        accent=['#c8f67c','#ffc887','#94e4dd','#f9a785','#f1e89a'][n]
        draw.text((60,130),'ML   /   QUICK STUDY',font=small,fill=accent)
        draw.text((60,1020),f'0{n+1}   /   05',font=small,fill=accent)
        draw.line((60,1090,660,1090),fill='#496664',width=5)
        draw.line((60,1090,60+120*(n+1),1090),fill=accent,width=6)
        for size in range(75,14,-2):
            large=ImageFont.truetype(font,size)
            words=scene['screen'].split()
            text=[words[0]]
            for w in words[1:]:
                if draw.textlength(text[-1]+' '+w,font=large)<596: text[-1]+=' '+w
                else: text.append(w)
            if len(text)<=5 and max(draw.textlength(s,font=large) for s in text)<=600: break
        else: raise ValueError('Use shorter words for the storyboard.')
        for j,s in enumerate(text):
            draw.text((60,570+(j-len(text)/2)*(size+14)),s,font=large,fill=accent if j==len(text)-1 else '#ffffff')
        frame=folder/f'card-{n}.png'
        picture.save(frame)
        frames.append(frame)
    subprocess.run(['ffmpeg','-v','error','-y','-framerate','1/6','-i',str(folder/'card-%d.png'),
                    '-filter:v','fps=24,fade=in:d=0.2,fade=out:st=29.7:d=0.3','-t','30','-an','-pix_fmt','yuv420p',
                    '-c:v','libx264','-movflags','+faststart',str(folder/'storyboard.mp4')],check=True,timeout=120)
