"""Upload an existing, reviewed Short without consuming another Saral output."""
import argparse
import datetime as dt
import json
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo
import yaml
from . import youtube

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('artifact_dir', type=Path)
    ap.add_argument('--check', action='store_true')
    args = ap.parse_args()
    videos = list(args.artifact_dir.rglob('*.mp4'))
    if len(videos) != 1:
        raise SystemExit('Expected exactly one generated MP4.')
    video = videos[0]
    match = re.fullmatch(r'(\d{4}\.\d{4,5})_reel', video.stem)
    if not match or video.stat().st_size < 10000:
        raise SystemExit('Expected a nonempty arXiv Short.')
    paper_id = match.group(1)
    reviewed = Path('metadata') / video.with_suffix('.json').name
    meta = json.loads((reviewed if reviewed.exists() else video.with_suffix('.json')).read_text(encoding='utf-8'))
    if not 1 <= len(meta['title']) <= 100 or len(meta['description']) > 5000:
        raise SystemExit('Invalid metadata lengths.')
    cfg = yaml.safe_load(Path('config.yaml').read_text(encoding='utf-8'))
    history_path = Path('history.json')
    history = json.loads(history_path.read_text(encoding='utf-8'))
    if history['posted'].get(paper_id, {}).get('short', {}).get('youtube_id'):
        raise SystemExit('This Short is already recorded as uploaded; refusing a duplicate.')
    print('Title:', meta['title'])
    if args.check:
        print('Validated existing video and metadata; no upload performed.')
        return
    from googleapiclient.http import MediaFileUpload
    yt = youtube.client()
    request = yt.videos().insert(part='snippet,status', body=youtube.build_body(meta, None, cfg),
        media_body=MediaFileUpload(str(video), mimetype='video/mp4', chunksize=8 << 20, resumable=True),
        notifySubscribers=True)
    response = None
    while response is None:
        _, response = request.next_chunk(num_retries=5)
    vid = response['id']
    privacy = response.get('status', {}).get('privacyStatus', 'unknown')
    record = history['posted'].setdefault(paper_id, {})
    record.update(title=meta['title'], date=dt.datetime.now(ZoneInfo(cfg['timezone'])).date().isoformat())
    record['short'] = {'youtube_id': vid, 'title': meta['title'], 'publish': 'now', 'privacy_status': privacy}
    history_path.write_text(json.dumps(history, indent=1, ensure_ascii=False)+'\n', encoding='utf-8')
    result = {'youtube_id': vid, 'url': 'https://youtu.be/' + vid, 'privacy_status': privacy, 'title': meta['title']}
    Path('out').mkdir(exist_ok=True)
    Path('out/upload-result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
            f.write(f"Uploaded [{meta['title']}]({result['url']}); returned visibility: {privacy}\n")

if __name__ == '__main__':
    main()
