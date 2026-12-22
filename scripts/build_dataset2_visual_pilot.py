#!/usr/bin/env python3
"""Build a tiny AI-reviewed dataset-2 annotation pilot, never overwrite outputs."""
import hashlib
import json
import shutil
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1] / 'data'
OUT = ROOT / 'datasets/curation-v5-dataset2-visual-pilot'
# Boxes were estimated from original photographs before consulting either source label.
RECORDS = [
 ('001','5a2d0ec20556288e1f6c6bc9189024af9514fefccdd65e8fd5d6f0bbfc9019cc',(615,461),[(84,226,443,361)],'include_provisional','Water-filled cavity; bottom road damage may be separate; completeness uncertain.'),
 ('004','8dd271d95550775ad5c861e20b7578c5abcfe4d34b12a1e7ad15e99b0ccddfe9',(618,412),[(83,271,554,389),(207,218,381,258)],'include_provisional','Foreground cavity and less distinct rear cavity; rough left area and clipped edge may contain additional damage.'),
 ('002','d082a2b5839b8edabb82ca9316b9299486b5dda8be0021a77220e0638cdb38e5',(615,820),[(165,278,418,338)],'exclude_uncertain','Possible additional pothole on white marking; rough road edge ambiguous.'),
 ('003','e12820829b58a06bf8f91dd953c45b3b20ce05c525c1077b49be58ce3a91ef46',(392,806),[],'exclude_uncertain','Possible shallow defect or repaired patch; no clear open pothole; not a verified negative.'),
 ('035','05a03a9bfc871c6678600c3a5268aa3e2c5a1734cc3ab64966333ff5d00da6ba',(549,412),[(174,175,361,270)],'exclude_uncertain','Likely defect but adjacent repaired/damaged areas and box boundary ambiguous.'),
 ('205','016506ce441a7e9c5ecccc6e2de25c0d38a207c255a1afe79e632fca5f727a01',(549,412),[(105,55,548,326)],'exclude_uncertain','Water-filled depression could be road-edge erosion; boundary uncertain.'),
 ('324','002c15a5889ee676ce4ba4dbb0d861cba63baeed042b393698292533b2ce0e75',(392,806),[(47,288,307,626)],'exclude_uncertain','Damage may be old repair; whether two parts form one defect uncertain.'),
]

def main():
    if OUT.exists():
        raise SystemExit(f'Refusing to overwrite {OUT}')
    # Validate every source before creating anything.
    for ident, digest, size, boxes, _, _ in RECORDS:
        src = ROOT / f'dataset_2/IMG/Pothole-{ident}.jpg'
        assert hashlib.sha256(src.read_bytes()).hexdigest() == digest, src
        with Image.open(src) as im:
            assert im.size == size, src
            im.verify()
        for x1,y1,x2,y2 in boxes:
            assert 0 <= x1 < x2 <= size[0] and 0 <= y1 < y2 <= size[1]
    for sub in ('images','labels','overlays'):
        (OUT / sub).mkdir(parents=True, exist_ok=True)
    manifest=[]
    for ident,digest,(w,h),boxes,decision,note in RECORDS:
        src=ROOT / f'dataset_2/IMG/Pothole-{ident}.jpg'
        manifest.append(dict(image=str(src.relative_to(ROOT)),sha256=digest,width=w,height=h,boxes_xyxy=boxes,decision=decision,note=note,reviewer='AI vision model; independent image-first review; not human verified',source_annotations_used=False))
        if decision != 'include_provisional':
            continue
        shutil.copyfile(src,OUT/'images'/src.name)
        lines=[]
        with Image.open(src) as im:
            im=im.convert('RGB'); draw=ImageDraw.Draw(im)
            for x1,y1,x2,y2 in boxes:
                lines.append(f'0 {(x1+x2)/(2*w):.8f} {(y1+y2)/(2*h):.8f} {(x2-x1)/w:.8f} {(y2-y1)/h:.8f}')
                draw.rectangle((x1,y1,x2,y2),outline='red',width=3)
            im.save(OUT/'overlays'/f'Pothole-{ident}.png')
        (OUT/'labels'/f'Pothole-{ident}.txt').write_text('\n'.join(lines)+'\n')
    (OUT/'decisions.json').write_text(json.dumps(manifest,indent=2)+'\n')
    print(f'{OUT}: {len(manifest)} reviewed; 2 provisional images; 3 boxes; 5 excluded')

if __name__ == '__main__':
    main()
