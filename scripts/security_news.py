#!/usr/bin/env python3
"""
資安日報 Daily Security News Emailer
Scrapes iThome + Gartner security news, translates to Traditional Chinese,
sends via Resend at 08:00 Taipei time (triggered by GitHub Actions at 00:00 UTC).
"""

import os
import re
import sys
import datetime
import time
import pytz
import requests
import feedparser
from bs4 import BeautifulSoup
import resend

# ── Config ──────────────────────────────────────────────────────────────────
TAIPEI_TZ  = pytz.timezone('Asia/Taipei')
NOW_TAIPEI = datetime.datetime.now(TAIPEI_TZ)
TODAY      = NOW_TAIPEI.date()
YESTERDAY  = TODAY - datetime.timedelta(days=1)

TO_EMAIL = 'testtestcatcat@gmail.com'

HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/124.0.0.0 Safari/537.36'
    ),
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7',
}

SECURITY_KW = {
    'security', 'cyber', 'threat', 'breach', 'vulnerability', 'ransomware',
    'malware', 'phishing', 'zero trust', 'iam', 'siem', 'soc', 'endpoint',
    'cloud security', 'ai security', 'risk', 'compliance', 'gdpr',
    'data protection', 'identity', 'encryption', 'firewall', 'intrusion',
    'devsecops', 'zero-day', 'patch', 'credential', 'authentication', 'mfa',
    'dlp', 'ciso', 'nist', 'iso 27001', 'pentest', 'exploit', 'cve',
}

ITHOME_KW = {'資安', '安全', '駭客', '漏洞', '勒索', '惡意', '資料外洩', '攻擊', '防護', '加密'}


# ── Helpers ──────────────────────────────────────────────────────────────────
def translate(text: str, max_len: int = 800) -> str:
    if not text:
        return ''
    text = text[:max_len]
    try:
        from deep_translator import GoogleTranslator
        result = GoogleTranslator(source='auto', target='zh-TW').translate(text)
        return result or text
    except Exception as e:
        print(f'  [translate error] {e}')
        return text


def is_recent(d) -> bool:
    """True if date is today or yesterday (covers timezone lag)."""
    if d is None:
        return True
    if isinstance(d, datetime.datetime):
        d = d.astimezone(TAIPEI_TZ).date()
    return d >= YESTERDAY


def clean_summary(html_or_text: str, max_len: int = 300) -> str:
    text = BeautifulSoup(html_or_text, 'html.parser').get_text(separator=' ', strip=True)
    return text[:max_len].rstrip() + ('…' if len(text) > max_len else '')


# ── iThome ───────────────────────────────────────────────────────────────────
def scrape_ithome() -> list[dict]:
    articles: list[dict] = []
    seen: set[str] = set()

    # --- Method 1: RSS ---
    for rss_url in [
        'https://www.ithome.com.tw/rss',
        'https://www.ithome.com.tw/rss/security',
    ]:
        try:
            feed = feedparser.parse(rss_url)
            if not feed.entries:
                continue

            for entry in feed.entries[:60]:
                url   = entry.get('link', '').strip()
                title = entry.get('title', '').strip()
                if not url or url in seen:
                    continue

                # Date filter
                raw_date = entry.get('published_parsed') or entry.get('updated_parsed')
                if raw_date:
                    pub = datetime.datetime(*raw_date[:6], tzinfo=datetime.timezone.utc)
                    if not is_recent(pub):
                        continue

                # Security filter (for the main RSS which covers all topics)
                if 'security' not in rss_url:
                    tags = ' '.join(t.get('term', '') for t in getattr(entry, 'tags', []))
                    combined = (title + ' ' + tags).lower()
                    if not any(kw in combined for kw in ITHOME_KW | {'security', 'cyber'}):
                        continue

                seen.add(url)
                raw_sum = (
                    entry.get('summary', '') or
                    (entry.get('content', [{}])[0].get('value', ''))
                )
                articles.append({
                    'title':   title,
                    'url':     url,
                    'summary': clean_summary(raw_sum),
                    'source':  'iThome',
                })

            if articles:
                print(f'  iThome RSS ({rss_url}): {len(articles)} articles')
                break
        except Exception as e:
            print(f'  iThome RSS error ({rss_url}): {e}')

    # --- Method 2: Direct scraping (fallback) ---
    if not articles:
        try:
            resp = requests.get('https://www.ithome.com.tw/security', headers=HEADERS, timeout=20)
            resp.encoding = 'utf-8'
            soup = BeautifulSoup(resp.text, 'lxml')

            items = (
                soup.select('.views-row') or
                soup.select('article.node') or
                soup.select('[class*="article"]') or
                soup.select('article')
            )

            for item in items[:30]:
                a = (
                    item.select_one('h3 a, h2 a') or
                    item.select_one('.views-field-title a') or
                    item.select_one('a[href*="/news/"]')
                )
                if not a:
                    continue

                title = a.get_text(strip=True)
                href  = a.get('href', '')
                if not href.startswith('http'):
                    href = 'https://www.ithome.com.tw' + href
                if href in seen:
                    continue
                seen.add(href)

                sum_el = item.select_one('.views-field-body p, .summary, p')
                articles.append({
                    'title':   title,
                    'url':     href,
                    'summary': clean_summary(sum_el.get_text(strip=True) if sum_el else ''),
                    'source':  'iThome',
                })

            print(f'  iThome scrape: {len(articles)} articles')
        except Exception as e:
            print(f'  iThome scrape error: {e}')

    return articles


# ── Gartner ──────────────────────────────────────────────────────────────────
def scrape_gartner() -> list[dict]:
    articles: list[dict] = []
    seen: set[str] = set()

    for url in [
        'https://www.gartner.com/en/newsroom/press-releases',
        'https://www.gartner.com/en/newsroom',
    ]:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=25)
            if resp.status_code != 200:
                print(f'  Gartner {resp.status_code} for {url}')
                continue

            soup = BeautifulSoup(resp.text, 'lxml')

            items = (
                soup.select('[class*="press-release"]') or
                soup.select('[class*="newsroom-item"]') or
                soup.select('[class*="article-card"]') or
                soup.select('article') or
                soup.find_all('a', href=re.compile(r'/newsroom/press-releases/\d{4}/'))
            )
            print(f'  Gartner candidates: {len(items)} from {url}')

            for item in items[:50]:
                try:
                    # item might itself be an <a>
                    if getattr(item, 'name', '') == 'a':
                        a_tag = item
                    else:
                        a_tag = (
                            item.select_one('a[href*="/newsroom/"]') or
                            item.select_one('a[href*="/press-releases/"]') or
                            item.select_one('h3 a, h2 a, h4 a') or
                            item.select_one('a')
                        )
                    if not a_tag:
                        continue

                    title_en = a_tag.get_text(strip=True)
                    href     = a_tag.get('href', '')
                    if not href.startswith('http'):
                        href = 'https://www.gartner.com' + href

                    if not title_en or href in seen:
                        continue

                    # Security keyword filter
                    if not any(kw in title_en.lower() for kw in SECURITY_KW):
                        continue

                    # Date filter
                    parent = item if getattr(item, 'name', '') != 'a' else item.find_parent(['div', 'article', 'li'])
                    date_el = parent.select_one('time, [class*="date"]') if parent else None
                    if date_el:
                        raw = date_el.get('datetime', '') or date_el.get_text(strip=True)
                        for fmt in ('%Y-%m-%d', '%B %d, %Y', '%Y-%m-%dT%H:%M:%S'):
                            try:
                                d = datetime.datetime.strptime(raw[:19], fmt).date()
                                if not is_recent(d):
                                    title_en = None  # signal to skip
                                break
                            except ValueError:
                                continue
                    if not title_en:
                        continue

                    seen.add(href)

                    # English summary
                    sum_el   = (parent or item).select_one('p, [class*="summary"], [class*="excerpt"]') if parent else None
                    sum_en   = clean_summary(sum_el.get_text(strip=True) if sum_el else '', 500)

                    # Translate
                    print(f'  Translating: {title_en[:60]}…')
                    title_zh = translate(title_en)
                    sum_zh   = translate(sum_en) if sum_en else ''
                    time.sleep(0.4)

                    articles.append({
                        'title':      title_zh,
                        'title_en':   title_en,
                        'url':        href,
                        'summary':    sum_zh,
                        'summary_en': sum_en,
                        'source':     'Gartner',
                    })
                except Exception as e:
                    print(f'  Gartner item error: {e}')

            if articles:
                break
        except Exception as e:
            print(f'  Gartner fetch error ({url}): {e}')

    print(f'  Gartner security articles: {len(articles)}')
    return articles


# ── Email HTML ───────────────────────────────────────────────────────────────
def build_html(ithome: list[dict], gartner: list[dict]) -> str:
    today_str = TODAY.strftime('%Y年%m月%d日')
    total     = len(ithome) + len(gartner)

    def card(a: dict, color: str) -> str:
        title_en_line = (
            f'<div style="color:#999;font-size:12px;margin-top:3px;font-style:italic;">'
            f'{a["title_en"]}</div>'
        ) if a.get('title_en') else ''

        summary_line = (
            f'<div style="color:#444;font-size:14px;margin:8px 0;line-height:1.6;">'
            f'{a["summary"]}</div>'
        ) if a.get('summary') else ''

        short_url = a['url'][:80] + ('…' if len(a['url']) > 80 else '')

        return f'''
        <div style="margin-bottom:14px;padding:14px 16px;background:#fafafa;
                    border-radius:8px;border-left:4px solid {color};">
            <div style="font-size:15px;font-weight:600;line-height:1.4;">
                <a href="{a['url']}" style="color:{color};text-decoration:none;">{a['title']}</a>
            </div>
            {title_en_line}
            {summary_line}
            <div style="font-size:11px;color:#bbb;margin-top:6px;">
                🔗 <a href="{a['url']}" style="color:#bbb;text-decoration:none;">{short_url}</a>
            </div>
        </div>'''

    def section(title: str, items: list[dict], color: str, icon: str, note: str = '') -> str:
        body = ''.join(card(a, color) for a in items) if items else \
               f'<p style="color:#aaa;font-style:italic;font-size:14px;">今日暫無相關新聞</p>'
        badge = f' <span style="font-weight:400;font-size:12px;color:#aaa;">({len(items)} 篇{note})</span>'
        return f'''
        <div style="background:#fff;border-radius:12px;padding:20px 24px;
                    margin-bottom:16px;box-shadow:0 1px 4px rgba(0,0,0,0.06);">
            <h2 style="margin:0 0 14px;font-size:15px;color:{color};">
                {icon} {title}{badge}
            </h2>
            {body}
        </div>'''

    ithome_sec  = section('iThome 資安新聞',  ithome,  '#0ea5e9', '📰')
    gartner_sec = section('Gartner 資安新聞', gartner, '#8b5cf6', '🔍', '，已翻譯')

    return f'''<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
</head>
<body style="margin:0;padding:0;background:#f1f5f9;
             font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Arial,sans-serif;">
<div style="max-width:680px;margin:0 auto;padding:24px 16px;">

  <!-- Header -->
  <div style="background:linear-gradient(135deg,#1e1b4b 0%,#312e81 50%,#4c1d95 100%);
              padding:32px 24px;border-radius:14px;text-align:center;margin-bottom:20px;">
    <div style="font-size:40px;margin-bottom:10px;letter-spacing:4px;">👾 👾</div>
    <h1 style="color:#fff;margin:0;font-size:22px;font-weight:700;letter-spacing:0.5px;">
      資安新聞 News 叮咚
    </h1>
    <div style="color:rgba(255,255,255,0.8);margin-top:10px;font-size:13px;">
      📅 {today_str} &nbsp;·&nbsp; 共 <strong style="color:#fff;">{total}</strong> 篇資安新聞
    </div>
  </div>

  {ithome_sec}
  {gartner_sec}

  <!-- Footer -->
  <div style="text-align:center;padding:16px;color:#94a3b8;font-size:11px;">
    <p style="margin:0;">🤖 由 GitHub Actions 自動發送 · 台北時間每日 08:00</p>
    <p style="margin:4px 0 0;">資料來源：iThome · Gartner Newsroom</p>
  </div>

</div>
</body>
</html>'''


# ── Main ─────────────────────────────────────────────────────────────────────
def main():
    print(f'[{NOW_TAIPEI.strftime("%Y-%m-%d %H:%M")} TPE] 資安日報啟動')

    print('\n=== iThome ===')
    ithome_articles = scrape_ithome()

    print('\n=== Gartner ===')
    gartner_articles = scrape_gartner()

    total = len(ithome_articles) + len(gartner_articles)
    print(f'\n合計 {total} 篇 (iThome: {len(ithome_articles)}, Gartner: {len(gartner_articles)})')

    # Send via Resend
    api_key = os.environ.get('RESEND_API_KEY', '')
    if not api_key:
        print('ERROR: RESEND_API_KEY not set')
        sys.exit(1)

    from_email = os.environ.get('FROM_EMAIL', 'onboarding@resend.dev')
    today_str  = TODAY.strftime('%Y/%m/%d')
    subject    = f'資安新聞 News叮咚 👾 👾 資安日報 [{today_str}]'

    resend.api_key = api_key

    result = resend.Emails.send({
        'from':    from_email,
        'to':      [TO_EMAIL],
        'subject': subject,
        'html':    build_html(ithome_articles, gartner_articles),
    })

    print(f'\n✅ 信件已送出！ID: {result.get("id", "N/A")}')
    print(f'   收件人: {TO_EMAIL}')
    print(f'   主旨: {subject}')


if __name__ == '__main__':
    main()
