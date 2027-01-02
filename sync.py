import os
import csv
import json
import re
import time
import random
import argparse
import urllib.request
import urllib.error
import urllib.parse
import html
try:
    from concurrent.futures import ThreadPoolExecutor, as_completed
except Exception:
    ThreadPoolExecutor = None
    as_completed = None

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
CURATED_PATH = os.path.join(DATA_DIR, 'curated.json')
MOVIES_DATA_PATH = os.path.join(DATA_DIR, 'movies_data.json')
POSTERS_PATH = os.path.join(DATA_DIR, 'posters.json')
TRAILERS_PATH = os.path.join(DATA_DIR, 'trailers.json')
IMDB_SYNC_PATH = os.path.join(DATA_DIR, 'imdb_sync.json')
INDEX_HTML_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'index.html')

IMDB_ID_RE = re.compile(r'^tt\d{7,10}$')
YOUTUBE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{11}$')
MAX_WORKERS = 6
MAX_TRAILER_FETCH_PER_RUN = 30


def is_imdb_id(val):
    return isinstance(val, str) and bool(IMDB_ID_RE.match(val.strip()))


def _fetch_text(url, timeout=6, retries=2):
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode('utf-8', errors='ignore')
        except urllib.error.HTTPError as e:
            if e.code == 404 or attempt == retries:
                return None
        except Exception:
            if attempt == retries:
                return None
        time.sleep(0.4 * (attempt + 1))
    return None


def _normalize_poster_url(raw_url):
    if raw_url and raw_url.endswith('._V1_.jpg'):
        return raw_url[:-9] + '._V1_QL75_UX380_CR0,0,380,562_.jpg'
    return raw_url or ''


def fetch_imdb_suggest(const):
    if not is_imdb_id(const):
        return '', '', '', ''
    url = f'https://v2.sg.media-imdb.com/suggests/{const[0].lower()}/{const}.json'
    text = _fetch_text(url, timeout=5, retries=2)
    if not text:
        return '', '', '', ''
    m = re.search(r'\((\{.*\})\)', text)
    if not m:
        return '', '', '', ''
    try:
        payload = json.loads(m.group(1))
    except Exception:
        return '', '', '', ''
    for item in payload.get('d', []):
        if item.get('id') == const:
            poster = _normalize_poster_url(item['i'][0]) if item.get('i') else ''
            return item.get('l', ''), item.get('q', ''), str(item.get('y', '')), poster
    return '', '', '', ''


def fetch_poster(const):
    _, _, _, poster = fetch_imdb_suggest(const)
    return poster


def fetch_movie_meta(const):
    if not is_imdb_id(const):
        return None
    meta = {
        'Position': '',
        'Const': const,
        'Created': '',
        'Modified': '',
        'Description': '',
        'Title': const,
        'Original Title': '',
        'URL': f'https://www.imdb.com/title/{const}/',
        'Title Type': 'Movie',
        'IMDb Rating': '',
        'Runtime (mins)': '',
        'Year': '',
        'Genres': '',
        'Num Votes': '',
        'Release Date': '',
        'Directors': '',
        'Your Rating': '',
        'Date Rated': '',
        'Poster': ''
    }

    suggest_title, suggest_q, suggest_year, suggest_poster = fetch_imdb_suggest(const)
    if suggest_title:
        meta['Title'] = suggest_title
    if suggest_year:
        meta['Year'] = suggest_year
    if suggest_poster:
        meta['Poster'] = suggest_poster

    kinds = ['series', 'movie'] if 'tv' in suggest_q.lower() else ['movie', 'series']
    for kind in kinds:
        url = f'https://v3-cinemeta.strem.io/meta/{kind}/{const}.json'
        text = _fetch_text(url, timeout=6, retries=1)
        if not text:
            continue
        try:
            d = json.loads(text)
        except Exception:
            continue
        cm = d.get('meta')
        if not cm:
            continue
        c_name = cm.get('name', '')
        t1 = re.sub(r'[^a-z0-9]', '', (suggest_title or meta['Title']).lower())
        t2 = re.sub(r'[^a-z0-9]', '', c_name.lower())
        if suggest_title and t1 and t2 and not (t1 == t2 or t1 in t2 or t2 in t1):
            continue

        if c_name:
            meta['Title'] = html.unescape(c_name)
        if cm.get('year'):
            meta['Year'] = str(cm['year'])
        if cm.get('imdbRating'):
            meta['IMDb Rating'] = str(cm['imdbRating'])
        if cm.get('runtime'):
            m_rt = re.search(r'(\d+)', str(cm['runtime']))
            if m_rt:
                meta['Runtime (mins)'] = m_rt.group(1)
        if cm.get('genres') and isinstance(cm['genres'], list):
            meta['Genres'] = html.unescape(', '.join(cm['genres']))
        dirs = cm.get('director')
        if dirs and isinstance(dirs, list):
            meta['Directors'] = html.unescape(', '.join(dirs))
        elif cm.get('writer') and isinstance(cm['writer'], list):
            meta['Directors'] = html.unescape(', '.join(cm['writer']))
        if not meta['Poster'] and cm.get('poster'):
            meta['Poster'] = cm['poster']
        break

    return meta


def is_incomplete_meta(m):
    if not isinstance(m, dict):
        return True
    const = (m.get('Const') or '').strip()
    title = (m.get('Title') or '').strip()
    return not title or title == const or (not m.get('Year') and not m.get('IMDb Rating'))


def _run_batch(fn, items):
    results = {}
    unique = [c for c in dict.fromkeys(items) if is_imdb_id(c)]
    if not unique:
        return results
    if ThreadPoolExecutor is None:
        for c in unique:
            try:
                val = fn(c)
                if val:
                    results[c] = val
            except Exception:
                pass
        return results
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        future_map = {pool.submit(fn, c): c for c in unique}
        for future in as_completed(future_map):
            c = future_map[future]
            try:
                val = future.result()
                if val:
                    results[c] = val
            except Exception:
                pass
    return results


def fetch_meta_batch(consts):
    return _run_batch(fetch_movie_meta, consts)


def fetch_posters_batch(consts):
    return _run_batch(fetch_poster, consts)


def is_youtube_id(val):
    return isinstance(val, str) and bool(YOUTUBE_ID_RE.match(val.strip()))


def _extract_cinemeta_trailer(meta):
    if not isinstance(meta, dict):
        return ''
    trailers = meta.get('trailers')
    if isinstance(trailers, list):
        for t in trailers:
            if isinstance(t, dict) and t.get('type') == 'Trailer' and is_youtube_id(t.get('source', '')):
                return t['source'].strip()
        for t in trailers:
            if isinstance(t, dict) and is_youtube_id(t.get('source', '')):
                return t['source'].strip()
    streams = meta.get('trailerStreams')
    if isinstance(streams, list):
        for s in streams:
            if isinstance(s, dict) and is_youtube_id(s.get('ytId', '')):
                return s['ytId'].strip()
    return ''


def fetch_cinemeta_trailer(const, title_type=''):
    if not is_imdb_id(const):
        return ''
    is_series = isinstance(title_type, str) and ('series' in title_type.lower() or 'tv' in title_type.lower())
    kinds = ['series', 'movie'] if is_series else ['movie', 'series']
    for kind in kinds:
        text = _fetch_text(f'https://v3-cinemeta.strem.io/meta/{kind}/{const}.json', timeout=6, retries=1)
        if not text:
            continue
        try:
            d = json.loads(text)
        except Exception:
            continue
        yt_id = _extract_cinemeta_trailer(d.get('meta'))
        if yt_id:
            return yt_id
    return ''


def extract_first_youtube_video_id(html_text):
    if not html_text:
        return ''
    m = re.search(r'var ytInitialData\s*=\s*(\{.*?\});</script>', html_text)
    if not m:
        return ''
    try:
        data = json.loads(m.group(1))
    except Exception:
        return ''

    sections = (
        data.get('contents', {})
        .get('twoColumnSearchResultsRenderer', {})
        .get('primaryContents', {})
        .get('sectionListRenderer', {})
        .get('contents', [])
    )
    for sec in sections:
        items = sec.get('itemSectionRenderer', {}).get('contents', [])
        for item in items:
            vr = item.get('videoRenderer')
            if isinstance(vr, dict):
                vid = vr.get('videoId', '')
                if is_youtube_id(vid):
                    return vid.strip()
    return ''


def fetch_youtube_trailer(title, year='', director=''):
    if not title:
        return ''
    year_m = re.search(r'\b(19\d{2}|20\d{2})\b', str(year or ''))
    year_str = year_m.group(1) if year_m else ''
    first_dir = director.split(',')[0].strip() if director else ''
    query = ' '.join(p for p in (title, year_str, first_dir, 'official trailer') if p).strip()
    url = f'https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}'
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
        'Accept-Language': 'en-US,en;q=0.9',
        'Cookie': 'CONSENT=YES+cb'
    }
    html_text = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=8) as resp:
                html_text = resp.read().decode('utf-8', errors='ignore')
            break
        except Exception:
            if attempt == 0:
                time.sleep(0.5)
    return extract_first_youtube_video_id(html_text)


def fetch_movie_trailer(movie):
    if not isinstance(movie, dict):
        return ''
    const = (movie.get('Const') or '').strip()
    yt_id = fetch_cinemeta_trailer(const, movie.get('Title Type', ''))
    if yt_id:
        return yt_id
    return fetch_youtube_trailer(movie.get('Title', ''), movie.get('Year', ''), movie.get('Directors', ''))


def fetch_trailers_batch(movies_map, consts):
    results = {}
    unique = [c for c in dict.fromkeys(consts) if is_imdb_id(c) and c in movies_map]
    if not unique:
        return results
    if ThreadPoolExecutor is None:
        for c in unique:
            try:
                val = fetch_movie_trailer(movies_map[c])
                if val:
                    results[c] = val
            except Exception:
                pass
        return results
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        future_map = {pool.submit(fetch_movie_trailer, movies_map[c]): c for c in unique}
        for future in as_completed(future_map):
            c = future_map[future]
            try:
                val = future.result()
                if val:
                    results[c] = val
            except Exception:
                pass
    return results


def load_csv(csv_path):
    movies = []
    for enc in ('utf-8', 'utf-8-sig', 'cp1252', 'latin-1'):
        try:
            with open(csv_path, 'r', encoding=enc) as f:
                for row in csv.DictReader(f):
                    if row.get('Const'):
                        cleaned = {k.strip(): (v.strip() if v else '') for k, v in row.items() if k}
                        movies.append(cleaned)
            return movies
        except UnicodeDecodeError:
            continue
    return movies


def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return default
    return default


def save_json(path, data):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def safe_json_dumps(obj):
    return json.dumps(obj, ensure_ascii=False).replace('<', '\\u003c').replace('>', '\\u003e')


def parse_valid_ratings(raw):
    valid = {}
    if not isinstance(raw, dict):
        return valid
    for k, v in raw.items():
        if is_imdb_id(k):
            s = str(v).strip()
            if s.isdigit() and 1 <= int(s) <= 10:
                valid[k.strip()] = str(int(s))
    return valid


def filter_imdb_ids(items):
    if not isinstance(items, list):
        return []
    return [c.strip() for c in items if is_imdb_id(c)]


def parse_csv_ids(raw):
    if not raw:
        return []
    return [c.strip() for c in raw.split(',') if is_imdb_id(c)]


def parse_yearly_top10(raw):
    result = {}
    if not isinstance(raw, dict):
        return result
    for year, ids in raw.items():
        y = str(year).strip()
        if re.match(r'^\d{4}$', y) and isinstance(ids, list):
            result[y] = list(dict.fromkeys(filter_imdb_ids(ids)))[:10]
    return result


def update_index_html(html_path, data):
    if not os.path.exists(html_path):
        return
    with open(html_path, 'r', encoding='utf-8') as f:
        content = f.read()

    embed_payload = dict(data)
    embed_payload['trailers'] = load_json(TRAILERS_PATH, {})
    payload_json = safe_json_dumps(embed_payload)
    block = (
        '<!-- ARCHIVE_DATA_START -->\n'
        f'<script id="archive-data" type="application/json">{payload_json}</script>\n'
        '<!-- ARCHIVE_DATA_END -->'
    )

    pattern = r'<!-- ARCHIVE_DATA_START -->.*?<!-- ARCHIVE_DATA_END -->'
    if re.search(pattern, content, flags=re.DOTALL):
        updated = re.sub(pattern, lambda _: block, content, count=1, flags=re.DOTALL)
    else:
        raise RuntimeError('ARCHIVE_DATA markers not found in index.html')

    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(updated)


def main():
    parser = argparse.ArgumentParser(description='Synchronize Cinema Archive with IMDb')
    parser.add_argument('--csv', help='Path to exported IMDb Watchlist CSV file')
    parser.add_argument('--ids', help='Comma-separated IMDb Const IDs for Watchlist')
    parser.add_argument('--watched-ids', help='Comma-separated IMDb Const IDs for Watched')
    parser.add_argument('--curated-json', help='JSON string with curated lists')
    parser.add_argument('--ratings-json', help='JSON map of IMDb Const ID to user rating')
    parser.add_argument('--replace-ratings', action='store_true', help='Replace watched and ratings lists completely')
    parser.add_argument('--add', help='Add a single IMDb Const to collection (e.g. tt1234567)')
    parser.add_argument('--add-towatch', help='Add IMDb Const to Ready to Watch')
    parser.add_argument('--add-comingsoon', help='Add IMDb Const to Coming Soon')
    parser.add_argument('--add-fav', help='Add IMDb Const to Favorites')
    parser.add_argument('--random', action='store_true', help='Pick random film from Ready to Watch')
    parser.add_argument('--all-trailers', action='store_true', help='Fetch trailers for all missing films without per-run limit')
    args = parser.parse_args()

    curated = load_json(CURATED_PATH, {'favorites': [], 'top10_to_watch': [], 'awaiting_digital': [], 'watched': [], 'ratings': {}, 'cinema_pick': '', 'yearly_top10': {}, 'yearly_top10_order': []})
    if not isinstance(curated.get('ratings'), dict):
        curated['ratings'] = {}
    if not isinstance(curated.get('cinema_pick'), str):
        curated['cinema_pick'] = ''
    curated['yearly_top10'] = parse_yearly_top10(curated.get('yearly_top10'))
    if not isinstance(curated.get('yearly_top10_order'), list):
        curated['yearly_top10_order'] = []

    posters = load_json(POSTERS_PATH, {})
    trailers = load_json(TRAILERS_PATH, {})
    if not isinstance(trailers, dict):
        trailers = {}
    existing_data = load_json(MOVIES_DATA_PATH, {'favorites': [], 'to_watch': [], 'waiting': [], 'watched_ids': [], 'watched_archive': [], 'ratings': {}, 'all': []})

    env_ids = os.environ.get('INPUT_IDS', '').strip()
    env_watched_ids = os.environ.get('INPUT_WATCHED_IDS', '').strip()
    env_curated_json = os.environ.get('INPUT_CURATED_JSON', '').strip()
    env_ratings_json = os.environ.get('INPUT_RATINGS_JSON', '').strip()
    replace_ratings = args.replace_ratings or (os.environ.get('INPUT_REPLACE_RATINGS', '').strip().lower() == 'true')

    sync_file_payload = None
    has_direct_sync_inputs = any([args.ids, env_ids, args.watched_ids, env_watched_ids, args.ratings_json, env_ratings_json])
    if not has_direct_sync_inputs and os.path.exists(IMDB_SYNC_PATH):
        candidate = load_json(IMDB_SYNC_PATH, None)
        if isinstance(candidate, dict) and not candidate.get('processed'):
            sync_file_payload = candidate
            replace_ratings = replace_ratings or bool(candidate.get('replace_ratings'))

    curated_has_ratings = False
    curated_input = args.curated_json or env_curated_json
    if curated_input:
        try:
            parsed = json.loads(curated_input)
            if isinstance(parsed.get('favorites'), list):
                curated['favorites'] = filter_imdb_ids(parsed['favorites'])
            if 'top10_to_watch' in parsed or 'to_watch' in parsed:
                raw_tw = parsed.get('top10_to_watch') or parsed.get('to_watch', [])
                if isinstance(raw_tw, list):
                    curated['top10_to_watch'] = filter_imdb_ids(raw_tw)
            if 'awaiting_digital' in parsed or 'waiting' in parsed:
                raw_w = parsed.get('awaiting_digital') or parsed.get('waiting', [])
                if isinstance(raw_w, list):
                    curated['awaiting_digital'] = filter_imdb_ids(raw_w)
            if isinstance(parsed.get('watched'), list):
                curated['watched'] = filter_imdb_ids(parsed['watched'])
            if isinstance(parsed.get('ratings'), dict):
                curated['ratings'] = parse_valid_ratings(parsed['ratings'])
                curated_has_ratings = True
            if 'cinema_pick' in parsed:
                raw_pick = parsed.get('cinema_pick')
                curated['cinema_pick'] = raw_pick.strip() if is_imdb_id(raw_pick) else ''
            if 'yearly_top10' in parsed:
                curated['yearly_top10'] = parse_yearly_top10(parsed.get('yearly_top10'))
            if isinstance(parsed.get('yearly_top10_order'), list):
                curated['yearly_top10_order'] = list(dict.fromkeys(
                    str(y).strip() for y in parsed['yearly_top10_order'] if re.match(r'^\d{4}$', str(y).strip())
                ))
        except Exception as e:
            print(f'Error parsing curated JSON: {e}')

    watched_input = args.watched_ids or env_watched_ids
    parsed_w = parse_csv_ids(watched_input)
    if not parsed_w and sync_file_payload and isinstance(sync_file_payload.get('watched_ids'), list):
        parsed_w = filter_imdb_ids(sync_file_payload['watched_ids'])
    if parsed_w:
        if replace_ratings:
            curated['watched'] = list(dict.fromkeys(parsed_w))
        else:
            curated['watched'] = list(dict.fromkeys(parsed_w + curated.get('watched', [])))

    ratings_input = args.ratings_json or env_ratings_json
    parsed_r = {}
    if ratings_input:
        try:
            parsed_r = parse_valid_ratings(json.loads(ratings_input))
        except Exception as e:
            print(f'Error parsing ratings JSON: {e}')
    elif sync_file_payload and isinstance(sync_file_payload.get('ratings'), dict):
        parsed_r = parse_valid_ratings(sync_file_payload['ratings'])

    if parsed_r:
        if replace_ratings:
            curated['ratings'] = parsed_r
            curated_has_ratings = True
        else:
            curated['ratings'].update(parsed_r)
        for k in parsed_r:
            if k not in curated.get('watched', []):
                curated.setdefault('watched', []).append(k)

    if args.random:
        to_watch_list = existing_data.get('to_watch', [])
        if not to_watch_list:
            print('No films in Ready to Watch.')
            return
        picked = random.choice(to_watch_list)
        print('Random pick from Ready to Watch:')
        print(f"Title: {picked.get('Title')} ({picked.get('Year', '')})")
        if picked.get('Directors'):
            print(f"Director: {picked.get('Directors')}")
        if picked.get('IMDb Rating'):
            print(f"IMDb Rating: * {picked.get('IMDb Rating')}")
        print(f"IMDb: {picked.get('URL')}")
        return

    csv_candidate = args.csv
    if not csv_candidate:
        for loc in (os.path.join(DATA_DIR, 'WATCHLIST.csv'), os.path.join(DATA_DIR, 'watchlist.csv'), 'WATCHLIST.csv', 'watchlist.csv'):
            if os.path.exists(loc):
                csv_candidate = loc
                break

    all_movies_map = {}
    for section in ('all', 'favorites', 'watched_archive', 'to_watch', 'waiting'):
        for m in existing_data.get(section, []):
            const = m.get('Const')
            if const and const not in all_movies_map:
                all_movies_map[const] = m

    preserved_movies_map = dict(all_movies_map)

    raw_ids = args.ids or env_ids
    provided_ids = parse_csv_ids(raw_ids)
    if not provided_ids and sync_file_payload and isinstance(sync_file_payload.get('ids'), list):
        provided_ids = filter_imdb_ids(sync_file_payload['ids'])

    if provided_ids:
        existing_all_count = len(existing_data.get('all', []))
        if existing_all_count > 20 and len(provided_ids) < existing_all_count * 0.5:
            print(f'Warning: incoming Watchlist ({len(provided_ids)}) is much smaller than existing ({existing_all_count}).')
        all_movies_map = {c: all_movies_map[c] for c in provided_ids if c in all_movies_map}
    elif csv_candidate and os.path.exists(csv_candidate):
        csv_movies = load_csv(csv_candidate)
        print(f'Importing {len(csv_movies)} movies from {csv_candidate}')
        for m in csv_movies:
            const = m.get('Const')
            if not is_imdb_id(const):
                continue
            if const in all_movies_map:
                existing_poster = all_movies_map[const].get('Poster', '')
                all_movies_map[const].update(m)
                if not all_movies_map[const].get('Poster') and existing_poster:
                    all_movies_map[const]['Poster'] = existing_poster
            else:
                all_movies_map[const] = m

    manual_consts = []
    if is_imdb_id(args.add):
        manual_consts.append(args.add.strip())
    for arg_val, key in (
        (args.add_towatch, 'top10_to_watch'),
        (args.add_comingsoon, 'awaiting_digital'),
        (args.add_fav, 'favorites'),
    ):
        if is_imdb_id(arg_val):
            c = arg_val.strip()
            manual_consts.append(c)
            if c not in curated.get(key, []):
                curated.setdefault(key, []).append(c)

    yearly_consts = [c for ids in curated.get('yearly_top10', {}).values() for c in ids]
    needed_consts = list(dict.fromkeys(
        provided_ids
        + manual_consts
        + curated.get('watched', [])
        + curated.get('favorites', [])
        + list(curated.get('ratings', {}).keys())
        + curated.get('top10_to_watch', [])
        + curated.get('awaiting_digital', [])
        + yearly_consts
    ))

    to_fetch = []
    for c in needed_consts:
        existing = all_movies_map.get(c) or preserved_movies_map.get(c)
        if not existing or is_incomplete_meta(existing):
            to_fetch.append(c)
        elif c not in all_movies_map:
            all_movies_map[c] = existing

    is_cron_run = not any([provided_ids, csv_candidate, manual_consts, parsed_w, parsed_r, curated_input])
    if is_cron_run:
        incomplete_existing = [c for c, m in all_movies_map.items() if is_incomplete_meta(m) and c not in to_fetch]
        to_fetch.extend(incomplete_existing[:20])

    if to_fetch:
        print(f'Fetching metadata for {len(to_fetch)} films (workers={MAX_WORKERS})...')
        fetched_map = fetch_meta_batch(to_fetch)
        for c, meta in fetched_map.items():
            prev = all_movies_map.get(c) or preserved_movies_map.get(c)
            if prev and is_incomplete_meta(meta) and not is_incomplete_meta(prev):
                all_movies_map[c] = prev
            else:
                if prev and not meta.get('Poster') and prev.get('Poster'):
                    meta['Poster'] = prev['Poster']
                all_movies_map[c] = meta

    ratings_map = curated.get('ratings', {})
    for m in all_movies_map.values():
        const = m.get('Const')
        if not const:
            continue
        if const in ratings_map:
            m['Your Rating'] = ratings_map[const]
        elif curated_has_ratings:
            m['Your Rating'] = ''

    watched_set = set(curated.get('watched', []))

    if provided_ids:
        all_movies = [all_movies_map[c] for c in provided_ids if c in all_movies_map and c not in watched_set]
    else:
        all_movies = [m for m in existing_data.get('all', []) if m.get('Const') in all_movies_map and m.get('Const') not in watched_set]
        if not all_movies and not existing_data.get('all'):
            all_movies = [m for m in all_movies_map.values() if m.get('Const') not in watched_set]

    for idx, m in enumerate(all_movies, 1):
        m['Position'] = str(idx)

    missing_posters = []
    for m in all_movies_map.values():
        const = m.get('Const')
        if not const:
            continue
        if not m.get('Poster'):
            if posters.get(const):
                m['Poster'] = posters[const]
            else:
                missing_posters.append(const)
        elif const not in posters:
            posters[const] = m['Poster']

    new_posters_count = 0
    if missing_posters:
        fetched_posters = fetch_posters_batch(missing_posters)
        for const, url in fetched_posters.items():
            posters[const] = url
            if const in all_movies_map:
                all_movies_map[const]['Poster'] = url
            new_posters_count += 1

    all_const_set = set(m['Const'] for m in all_movies if m.get('Const'))

    fav_ids = curated.get('favorites', [])
    to_watch_ids = curated.get('top10_to_watch', [])
    waiting_ids = curated.get('awaiting_digital', [])

    existing_fav_map = {m['Const']: m for m in existing_data.get('favorites', []) if m.get('Const')}
    favorites = []
    for idx, const in enumerate(fav_ids):
        item = all_movies_map.get(const) or existing_fav_map.get(const)
        if item:
            fav_item = dict(item)
            fav_item['Position'] = f'FAV {str(idx + 1).zfill(2)}'
            if not fav_item.get('Poster') and const in posters:
                fav_item['Poster'] = posters[const]
            favorites.append(fav_item)

    to_watch = []
    waiting = []
    for id_list, target_list in ((to_watch_ids, to_watch), (waiting_ids, waiting)):
        for const in id_list:
            item = all_movies_map.get(const) or preserved_movies_map.get(const)
            if item:
                curated_item = dict(item)
                if const in ratings_map:
                    curated_item['Your Rating'] = ratings_map[const]
                elif curated_has_ratings:
                    curated_item['Your Rating'] = ''
                if not curated_item.get('Poster') and const in posters:
                    curated_item['Poster'] = posters[const]
                elif curated_item.get('Poster') and const not in posters:
                    posters[const] = curated_item['Poster']
                if const not in all_movies_map:
                    all_movies_map[const] = curated_item
                target_list.append(curated_item)

    fav_const_set = set(m['Const'] for m in favorites if m.get('Const'))
    watched_archive = []
    for c in curated.get('watched', []):
        if c not in all_const_set and c not in fav_const_set and c in all_movies_map:
            arch_item = dict(all_movies_map[c])
            arch_item['Position'] = ''
            watched_archive.append(arch_item)

    to_watch_const_set = set(m['Const'] for m in to_watch if m.get('Const'))
    current_pick = curated.get('cinema_pick', '')
    if not is_imdb_id(current_pick) or current_pick in watched_set or current_pick not in to_watch_const_set:
        current_pick = ''
    curated['cinema_pick'] = current_pick

    raw_years = curated.get('yearly_top10', {})
    ordered_years = [
        str(y).strip() for y in curated.get('yearly_top10_order', [])
        if str(y).strip() in raw_years
    ]
    for y in sorted(raw_years.keys(), reverse=True):
        if y not in ordered_years:
            ordered_years.append(y)
    curated['yearly_top10_order'] = ordered_years

    yearly_top10 = {}
    for year in ordered_years:
        year_list = []
        for idx, const in enumerate(raw_years[year][:10]):
            item = all_movies_map.get(const) or preserved_movies_map.get(const)
            if item:
                top_item = dict(item)
                top_item['Position'] = f'TOP {str(idx + 1).zfill(2)}'
                if const in ratings_map:
                    top_item['Your Rating'] = ratings_map[const]
                elif curated_has_ratings:
                    top_item['Your Rating'] = ''
                if not top_item.get('Poster') and const in posters:
                    top_item['Poster'] = posters[const]
                elif top_item.get('Poster') and const not in posters:
                    posters[const] = top_item['Poster']
                year_list.append(top_item)
        yearly_top10[year] = year_list

    priority_trailer_consts = list(dict.fromkeys(
        [m['Const'] for m in to_watch if m.get('Const')]
        + [m['Const'] for m in waiting if m.get('Const')]
        + [m['Const'] for m in favorites if m.get('Const')]
        + [m['Const'] for m in all_movies if m.get('Const')]
        + [m['Const'] for yl in yearly_top10.values() for m in yl if m.get('Const')]
        + [m['Const'] for m in watched_archive if m.get('Const')]
    ))
    missing_trailers = [
        c for c in priority_trailer_consts
        if not is_youtube_id(trailers.get(c, '')) and c in all_movies_map
    ]
    if not args.all_trailers:
        missing_trailers = missing_trailers[:MAX_TRAILER_FETCH_PER_RUN]

    new_trailers_count = 0
    if missing_trailers:
        print(f'Fetching trailers for {len(missing_trailers)} films (workers={MAX_WORKERS})...')
        fetched_trailers = fetch_trailers_batch(all_movies_map, missing_trailers)
        for const, yt_id in fetched_trailers.items():
            if is_youtube_id(yt_id):
                trailers[const] = yt_id
                new_trailers_count += 1

    final_data = {
        'favorites': favorites,
        'to_watch': to_watch,
        'waiting': waiting,
        'watched_ids': curated.get('watched', []),
        'watched_archive': watched_archive,
        'ratings': ratings_map,
        'cinema_pick': current_pick,
        'yearly_top10': yearly_top10,
        'yearly_top10_order': ordered_years,
        'all': all_movies
    }

    save_json(CURATED_PATH, curated)
    save_json(POSTERS_PATH, posters)
    save_json(TRAILERS_PATH, trailers)
    save_json(MOVIES_DATA_PATH, final_data)
    update_index_html(INDEX_HTML_PATH, final_data)

    if sync_file_payload is not None:
        sync_file_payload['processed'] = True
        save_json(IMDB_SYNC_PATH, sync_file_payload)

    print('Synchronization complete:')
    print(f'- Total films in archive: {len(all_movies)}')
    print(f'- Favorites: {len(favorites)}')
    print(f'- Top 10 to watch: {len(to_watch)}')
    print(f'- Coming soon: {len(waiting)}')
    print(f'- Watched films total: {len(curated.get("watched", []))}')
    print(f'- User ratings total: {len(ratings_map)}')
    if new_posters_count > 0:
        print(f'- New posters fetched: {new_posters_count}')
    if new_trailers_count > 0:
        print(f'- New trailers fetched: {new_trailers_count}')


if __name__ == '__main__':
    main()
