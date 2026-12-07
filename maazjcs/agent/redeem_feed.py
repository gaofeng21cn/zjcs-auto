"""Read text codes from the game's public TapTap official announcements."""
import json
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from urllib.request import Request, urlopen

BASE = 'https://www.taptap.cn'
INDEX = BASE + '/app/717836/topic?type=official'
CHINA = timezone(timedelta(hours=8))
AUTHOR = BASE + '/user/365160265'
LINK = re.compile(r'href="/moment/(\d+)\?group_id=819278(?:["&])')
MARKER = re.compile(r'(?:兑换码|礼包码)[ \t]*(?:[：:！!]|[—–-]{1,2})[ \t]*')
CODE = r'[A-Za-z0-9\u3400-\u9fff]{2,32}'
QUOTED = re.compile(rf'^[ \t]*(?:<({CODE})>|＜({CODE})＞|【({CODE})】|「({CODE})」|“({CODE})”)')


class AnnouncementBody(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.lines = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == 'div':
            if self.depth:
                self.depth += 1
            elif ('data-rich-content-index' in attributes and
                  'tap-rich-content__row-paragraph' in (attributes.get('class') or '').split()):
                self.lines.append('\n')
                self.depth = 1
        elif self.depth and tag == 'br':
            self.lines.append('\n')

    def handle_endtag(self, tag):
        if tag == 'div' and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.lines.append(data)


def extract_codes(body):
    lines = body.splitlines()
    for i, line in enumerate(lines):
        marker = MARKER.search(line)
        if not marker:
            continue
        tail = line[marker.end():].strip()
        if not tail and i + 1 < len(lines):
            tail = lines[i + 1].strip()
        quoted = QUOTED.match(tail)
        if quoted:
            yield next(code for code in quoted.groups() if code)
        elif re.fullmatch(CODE, tail) and re.search(r'[0-9]', tail):
            yield tail


def read_page(url):
    request = Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'text/html'})
    with urlopen(request, timeout=5) as response:
        if response.url != url:
            raise ValueError('官方公告地址发生跳转')
        data = response.read(2_000_001)
    if len(data) > 2_000_000:
        raise ValueError('公告页面超过大小限制')
    return data.decode('utf-8')


def read_post(html, post_url, today):
    for block in re.findall(r'<script\b[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S):
        metadata = json.loads(block)
        if not isinstance(metadata, dict) or metadata.get('@type') != 'NewsArticle':
            continue
        if metadata.get('mainEntityOfPage', {}).get('@id') != post_url:
            raise ValueError('公告地址与页面不符')
        if metadata.get('author', {}).get('url') != AUTHOR:
            return {}
        if '杖剑传说' not in metadata.get('headline', ''):
            return {}
        published = datetime.fromisoformat(metadata['datePublished']).astimezone(CHINA).date()
        if not today - timedelta(days=14) <= published <= today:
            return {}
        body = AnnouncementBody()
        body.feed(html)
        body.close()
        if not body.lines:
            raise ValueError('未找到官方公告正文')
        return {code: {'source': post_url, 'published': published.isoformat()}
                for code in extract_codes(''.join(body.lines))}
    raise ValueError('未找到公告作者及发布日期')


def check_announcements(today, fetch=read_page):
    ids = sorted(set(LINK.findall(unescape(fetch(INDEX)))), key=int, reverse=True)[:8]
    if not ids:
        raise ValueError('未找到官方公告列表')
    codes = {}
    failures = 0
    for post_id in ids:
        url = f'{BASE}/moment/{post_id}'
        try:
            for code, metadata in read_post(fetch(url), url, today).items():
                codes.setdefault(code, metadata)
        except (OSError, ValueError, KeyError) as exc:
            failures += 1
            print(f'[兑换码] 公告读取失败：{url}（{exc}）', flush=True)
            if failures >= 2:
                break
    return codes, not failures
