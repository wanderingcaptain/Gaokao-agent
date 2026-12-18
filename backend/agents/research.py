"""Read-only research connectors; never fetch arbitrary URLs on the application host."""
import hashlib
import json
import os
import re
import time
from functools import lru_cache
from urllib.parse import urlparse
from pathlib import Path

import httpx
from sqlalchemy import case, select, func, tuple_
from database.models import AdmissionRecord, SessionLocal, University
from agents.schemas import Query, Search
from tools.risk import city_name


def public_query(query):
    """Reject common contact/identity fields before sending a query to a third party."""
    query = Search(query=query).query.strip()
    if (re.search(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', query)
            or re.search(r'(?<!\d)(?:\d[ -]?){10,17}[\dXx](?!\d)', query)
            or re.search(r'(?:身份证|手机号|联系电话|考生号|准考证|姓名)\s*[:：]', query)):
        raise ValueError('搜索关键词含疑似身份或联系方式，请仅使用公开学校、专业与政策关键词')
    return query


async def search_web(query):
    query = public_query(query)
    key = os.getenv('TAVILY_API_KEY', '').strip()
    if not key:
        return {'ok': False, 'error': 'search_not_configured', 'sources': []}
    domains = re.findall(r'(?:^|\s)site:([a-zA-Z0-9.-]+)(?=\s|$)', query)
    options = {'search_depth': 'basic'}
    if domains:
        query = re.sub(r'(?:^|\s)site:[a-zA-Z0-9.-]+(?=\s|$)', '', query).strip()
        options = {'search_depth': 'advanced', 'include_domains': domains}
    try:
        async with httpx.AsyncClient(timeout=25, follow_redirects=False) as client:
            response = await client.post('https://api.tavily.com/search',
                headers={'Authorization': f'Bearer {key}'}, json={
                    'query': query, 'max_results': 5, **options,
                    'include_answer': False, 'include_raw_content': False})
            response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get('results'), list):
            raise ValueError('invalid search response')
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        error = 'search_rate_limited' if status == 429 else 'search_http_error'
        return {'ok': False, 'error': error, 'sources': []}
    except (httpx.RequestError, ValueError):
        return {'ok': False, 'error': 'search_unavailable', 'sources': []}
    official = [x.strip().lower().rstrip('.') for x in os.getenv('RESEARCH_OFFICIAL_DOMAINS',
                'eea.gd.gov.cn').split(',') if x.strip()]
    sources, seen = [], set()
    for row in payload['results'][:5]:
        if not isinstance(row, dict) or not isinstance(row.get('url'), str):
            continue
        url = row['url']
        try:
            parsed = urlparse(url)
            if (parsed.scheme != 'https' or not parsed.hostname or parsed.username
                    or parsed.password or parsed.port not in (None, 443)):
                continue
        except ValueError:
            continue
        hostname = parsed.hostname.lower().rstrip('.')
        known = any(hostname == d or hostname.endswith('.' + d) for d in official)
        excerpt = row.get('content')
        if not isinstance(excerpt, str) or not excerpt.strip():
            continue
        excerpt = excerpt[:6000]
        title = row.get('title') if isinstance(row.get('title'), str) else ''
        source = {'url': url, 'title': title[:500], 'text': excerpt,
            'authority': 'official_domain' if known else 'supplementary_unverified',
            'coverage': 'search_excerpt_not_full_document', 'verification': 'unverified'}
        digest = hashlib.sha256(json.dumps(source, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]
        source['source_id'] = 'web_' + digest
        if source['source_id'] not in seen:
            sources.append(source)
            seen.add(source['source_id'])
    return {'ok': True, 'sources': sources, 'returned': len(sources)}


@lru_cache(maxsize=4)
def cached_history_major_catalog(sessions, refresh_window):
    with sessions() as db:
        query = select(AdmissionRecord.province, AdmissionRecord.subject_type, AdmissionRecord.major_name).join(
            University, University.university_id == AdmissionRecord.university_id).distinct()
        return tuple(tuple(row) for row in db.execute(query))


@lru_cache(maxsize=1)
def school_directory_hosts():
    path = Path(__file__).resolve().parents[1] / 'database' / 'school_domains.json'
    directories = json.loads(path.read_text(encoding='utf-8'))['directories']
    return {school: host for directory in directories for school, host in directory['schools'].items()}


def school_website_host(school):
    if host := school_directory_hosts().get(school):
        return host
    with SessionLocal() as db:
        website = db.scalar(select(University.official_website).where(University.name == school))
    if not website:
        return ''
    host = urlparse(website if '://' in website else '//' + website).hostname or ''
    return host.lower().removeprefix('www.') if '.' in host else ''


def history_major_catalog():
    return cached_history_major_catalog(SessionLocal, int(time.monotonic() // 300))


def history_major_names(catalog, province='', subject_type=''):
    return sorted({name for region, subject, name in catalog
                   if name and (not province or province == region) and (not subject_type or subject_type == subject)})


def query_history(major='', offset=0, *, school='', city='', subject_type='',
                  enrollment_type='', years=None, limit=20, province='广东',
                  near_rank=None, target_year=None, history_candidate_id=None, major_names=(),
                  candidate_pairs=(), history_candidate_ids=()):
    """Page program groups, then fetch their complete history as immutable snapshots.

    Year filters select groups; histories retain all recorded years so a narrower
    search never overwrites a candidate with an incomplete snapshot.
    """
    args = Query(major=major, offset=offset, school=school, city=city,
                 subject_type=subject_type, enrollment_type=enrollment_type,
                 years=years or [], limit=limit)
    with SessionLocal() as db:
        if history_candidate_id is not None and not province:
            selected = db.get(AdmissionRecord, history_candidate_id)
            province = selected.province if selected else ''
        year_query = (select(AdmissionRecord.year)
                      .join(University, University.university_id == AdmissionRecord.university_id)
                      .where(AdmissionRecord.province == province))
        if args.subject_type:
            year_query = year_query.where(AdmissionRecord.subject_type == args.subject_type)
        covered_years = list(db.scalars(year_query.distinct().order_by(AdmissionRecord.year)))
        rank_year = None
        if near_rank is not None:
            ranked_years = year_query.where(AdmissionRecord.min_rank > 0)
            if target_year is not None:
                ranked_years = ranked_years.where(AdmissionRecord.year < target_year)
            rank_year = db.scalar(ranked_years.order_by(AdmissionRecord.year.desc()).limit(1))
        keys = (AdmissionRecord.university_id, AdmissionRecord.major_name,
                AdmissionRecord.enrollment_type, AdmissionRecord.subject_type)
        candidate_id = func.min(AdmissionRecord.id)
        base = select(*keys, candidate_id.label('candidate_id')).join(
            University, University.university_id == AdmissionRecord.university_id).where(
            AdmissionRecord.province == province)
        for column, value in ((AdmissionRecord.major_name, args.major), (University.name, args.school)):
            if value:
                base = base.where(column.contains(value, autoescape=True))
        if major_names:
            base = base.where(AdmissionRecord.major_name.in_(major_names))
        if candidate_pairs:
            base = base.where(tuple_(University.name, AdmissionRecord.major_name).in_(candidate_pairs))
        if args.city:
            city = city_name(args.city)
            base = base.where(University.city.in_([args.city, city, city + '市', city + '特别行政区']))
        for column, value in ((AdmissionRecord.subject_type, args.subject_type),
                              (AdmissionRecord.enrollment_type, args.enrollment_type)):
            if value:
                base = base.where(column == value)
        # HAVING preserves a stable group ID even if only selected years match.
        if args.years:
            base = base.having(func.max(AdmissionRecord.year.in_(args.years)) == 1)
        if history_candidate_id is not None:
            base = base.having(candidate_id == history_candidate_id)
        if history_candidate_ids:
            base = base.having(candidate_id.in_(history_candidate_ids))
        ordering = [candidate_id]
        if near_rank is not None:
            observed_rank = func.max(case((AdmissionRecord.year == rank_year, AdmissionRecord.min_rank)))
            base = base.having(observed_rank > 0)
            ordering.insert(0, func.abs(observed_rank - near_rank))
        grouped = base.group_by(*keys)
        total = db.scalar(select(func.count()).select_from(grouped.subquery()))
        groups = db.execute(grouped.order_by(*ordering).offset(args.offset).limit(args.limit)).all()
        candidates = []
        histories = {}
        universities = {}
        if groups:
            rows = db.scalars(select(AdmissionRecord).where(AdmissionRecord.province == province,
                tuple_(*keys).in_([tuple(group[:4]) for group in groups])).order_by(AdmissionRecord.year)).all()
            for row in rows:
                key = (row.university_id, row.major_name, row.enrollment_type, row.subject_type)
                histories.setdefault(key, []).append(row)
            universities = {u.university_id: u for u in db.scalars(select(University).where(
                University.university_id.in_({group[0] for group in groups})))}
        for group in groups:
            rows = histories[tuple(group[:4])]
            row = rows[-1]
            university = universities[row.university_id]
            candidates.append(history_snapshot(rows, university, group.candidate_id))
    next_offset = args.offset + len(candidates)
    return {'ok': True, 'province': province, 'covered_years': covered_years, 'candidates': candidates,
        'offset': args.offset, 'returned': len(candidates), 'total': total,
        'rank_year': rank_year,
        'next_offset': next_offset if next_offset < total else None,
        'remaining': max(0, total - next_offset),
        'warning': '历史记录不是目标年度资格；年份过滤仅筛选候选，历史保留全部年份；跨年同专业不重复入表'}


def history_snapshot(rows, university, candidate_id):
    row = rows[-1]
    item = {key: getattr(row, key) for key in ('id', 'university_id', 'major_name',
        'province', 'subject_type', 'year', 'min_score', 'min_rank', 'enrollment_count', 'enrollment_type')}
    item.update(candidate_id=candidate_id, university_name=university.name,
        city=university.city, university_type=university.university_type,
        is_sino_foreign=bool(university.is_sino_foreign), eligibility='unknown',
        admission_history=[{k: getattr(r, k) for k in ('year', 'min_score', 'min_rank',
            'max_score', 'avg_score', 'enrollment_count')} for r in rows])
    digest = hashlib.sha256(json.dumps(item, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]
    item['source_id'] = f'db_{candidate_id}_{digest}'
    return item


def plan_pool(province, subject_type, *, major_names=(), enrollment_type='普通类'):
    """Read all matching groups once. Only selected snapshots enter a conversation."""
    with SessionLocal() as db:
        fields = (AdmissionRecord.id, AdmissionRecord.university_id, AdmissionRecord.major_name,
                  AdmissionRecord.province, AdmissionRecord.subject_type, AdmissionRecord.year,
                  AdmissionRecord.min_score, AdmissionRecord.min_rank, AdmissionRecord.enrollment_count,
                  AdmissionRecord.enrollment_type, AdmissionRecord.max_score, AdmissionRecord.avg_score)
        query = select(*fields).where(AdmissionRecord.province == province,
            AdmissionRecord.subject_type == subject_type, AdmissionRecord.enrollment_type == enrollment_type)
        if major_names:
            query = query.where(AdmissionRecord.major_name.in_(major_names))
        universities = {u.university_id: u for u in db.scalars(select(University))}
        histories = {}
        for row in db.execute(query.order_by(AdmissionRecord.year)):
            if row.university_id in universities:
                histories.setdefault((row.university_id, row.major_name), []).append(row)
        return [history_snapshot(rows, universities[uid], min(r.id for r in rows))
                for (uid, _), rows in histories.items()]
