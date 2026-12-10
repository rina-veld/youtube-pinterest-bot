import json
import os
import random
import re
from datetime import datetime, date, timedelta
from urllib.parse import urlparse, parse_qs
from zoneinfo import ZoneInfo

CHANNEL_ID = 'UCXnamU55m6mfsIgIbpG3YfA'
TIMEZONE = ZoneInfo('Europe/Kaliningrad')
MAX_IN_31_DAYS = 28
HEADERS = ['title', 'description', 'image', 'link']


def clean_text(value):
    return ' '.join((value or '').split())


def shorten(value, limit):
    if len(value) <= limit:
        return value
    return value[:limit - 1].rstrip() + '…'


def video_id(link):
    parsed = urlparse(link)
    if parsed.hostname in ('youtube.com', 'www.youtube.com', 'm.youtube.com'):
        if parsed.path == '/watch':
            return parse_qs(parsed.query).get('v', [''])[0]
        if parsed.path.startswith('/shorts/'):
            return parsed.path.split('/')[2]
    if parsed.hostname == 'youtu.be':
        return parsed.path.strip('/')
    return ''


def read_history(rows, today):
    if not rows or [x.strip().lower() for x in rows[0][:4]] != HEADERS:
        raise RuntimeError('Expected headers A1:D1: title, description, image, link')
    if len(rows[0]) > 4 and rows[0][4] not in ('', 'queued_at'):
        raise RuntimeError('Column E must be empty or named queued_at')
    used, days = set(), []
    for row in rows[1:]:
        if not any(row):
            continue
        if len(row) < 5 or not video_id(row[3]):
            raise RuntimeError('Unexpected history row: check columns D and E')
        used.add(video_id(row[3]))
        try:
            day = date.fromisoformat(row[4])
        except ValueError:
            raise RuntimeError('Invalid date in history column E') from None
        if day > today:
            raise RuntimeError('Future date in history column E')
        days.append(day)
    recent_count = sum(day >= today - timedelta(days=30) for day in days)
    return used, today in days, recent_count


def youtube_get(resource, **params):
    import requests
    try:
        response = requests.get(
            f'https://www.googleapis.com/youtube/v3/{resource}',
            params={**params, 'key': os.environ['YOUTUBE_API_KEY']},
            timeout=30,
        )
    except requests.RequestException:
        raise RuntimeError(f'YouTube {resource}: network request failed') from None
    if not response.ok:
        try:
            reason = response.json()['error']['errors'][0]['reason']
        except (ValueError, KeyError, IndexError, TypeError):
            reason = 'unknown'
        raise RuntimeError(f'YouTube {resource}: HTTP {response.status_code} ({reason})')
    return response.json()


def all_upload_ids():
    result = youtube_get('channels', part='contentDetails', id=CHANNEL_ID)
    if not result.get('items'):
        raise RuntimeError('YouTube channel not found')
    uploads = result['items'][0]['contentDetails']['relatedPlaylists']['uploads']
    ids, token = [], None
    while True:
        params = dict(part='contentDetails', playlistId=uploads, maxResults=50)
        if token:
            params['pageToken'] = token
        page = youtube_get('playlistItems', **params)
        ids.extend(item['contentDetails']['videoId'] for item in page.get('items', [])
                   if item.get('contentDetails', {}).get('videoId'))
        token = page.get('nextPageToken')
        if not token:
            break
    return list(dict.fromkeys(ids))


def pin_data(video, today):
    snippet = video['snippet']
    if video.get('status', {}).get('privacyStatus') != 'public':
        return None
    if snippet.get('liveBroadcastContent', 'none') != 'none':
        return None
    thumbs = snippet.get('thumbnails', {})
    image = next((thumbs[k]['url'] for k in ('maxres', 'standard', 'high', 'medium', 'default')
                  if thumbs.get(k, {}).get('url')), None)
    title = clean_text(snippet.get('title'))
    if not image or not title:
        return None
    # Keep the original video title and relevant source text, without extra links.
    raw_desc = re.sub(r'https?://\S+|www\.\S+', '', snippet.get('description', ''))
    raw_desc = clean_text(raw_desc)
    intro = 'Watch on YouTube: ' + title
    description = intro + ('. ' + raw_desc if raw_desc else '')
    return [shorten(title, 100), shorten(description, 480), image,
            'https://www.youtube.com/watch?v=' + video['id'], today.isoformat()]


def main():
    import gspread
    credentials = json.loads(os.environ['GOOGLE_SHEETS_CREDENTIALS'])
    client = gspread.service_account_from_dict(
        credentials, scopes=['https://www.googleapis.com/auth/spreadsheets'])
    sheet = client.open_by_key(os.environ['SPREADSHEET_ID']).get_worksheet(0)
    today = datetime.now(TIMEZONE).date()
    rows = sheet.get_all_values()
    used, sent_today, recent_count = read_history(rows, today)
    if sent_today or recent_count >= MAX_IN_31_DAYS:
        print(f'Skipped: daily or rolling 31-day limit reached ({recent_count}).')
        return
    ids = all_upload_ids()
    print(f'Found {len(ids)} upload IDs; {len(used)} already queued.')
    remaining = [v for v in ids if v not in used]
    random.shuffle(remaining)
    for start in range(0, len(remaining), 50):
        batch = remaining[start:start + 50]
        response = youtube_get('videos', part='snippet,status', id=','.join(batch))
        videos = {v['id']: v for v in response.get('items', [])}
        for vid in batch:
            if vid not in videos:
                continue
            row = pin_data(videos[vid], today)
            if row is None:
                continue
            if len(rows[0]) < 5 or not rows[0][4]:
                sheet.update_acell('E1', 'queued_at')
            sheet.append_row(row, value_input_option='RAW', insert_data_option='INSERT_ROWS', table_range='A:E')
            print('Queued for IFTTT: ' + vid)
            return
    print('No unused public videos available. Nothing added.')


if __name__ == '__main__':
    main()
