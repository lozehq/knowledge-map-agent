#!/usr/bin/env python3
"""
微信公众号文章链接收集器
提取文章元数据（标题、链接、日期、公众号、级别）
"""

import argparse
import json
import sys
import re
from datetime import datetime, timedelta
from typing import List, Dict
import requests


class LinkCollector:
    """链接收集器"""

    def __init__(self, urls: List[str], days: int = 180):
        """
        初始化收集器

        Args:
            urls: 文章URL列表
            days: 最近N天（默认180天，约6个月）
        """
        self.urls = urls
        self.days = days
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        })

    def collect(self) -> List[Dict]:
        """
        收集文章元数据

        Returns:
            文章元数据列表
        """
        articles = []

        for url in self.urls:
            try:
                meta = self._extract_metadata(url)
                if meta and self._is_within_days(meta.get('date', '')):
                    articles.append(meta)
            except Exception as e:
                print(f"处理失败 {url}: {str(e)}", file=sys.stderr)
                continue

        return articles

    def _extract_metadata(self, url: str) -> Dict:
        """
        提取文章元数据

        Args:
            url: 文章URL

        Returns:
            元数据字典
        """
        try:
            response = self.session.get(url, timeout=30)
            response.raise_for_status()
        except Exception:
            return None

        html = response.text

        # 提取标题
        title = self._extract_title(html)

        # 提取日期
        date = self._extract_date(html)

        # 提取公众号名称
        account = self._extract_account(html)

        # 判断级别
        level = self._determine_level(account, title, url)

        return {
            'title': title,
            'url': url,
            'date': date,
            'account': account,
            'level': level
        }

    def _extract_title(self, html: str) -> str:
        """提取标题"""
        patterns = [
            r'<meta property="og:title" content="([^"]+)"',
            r'<title>([^<]+)</title>',
        ]

        for pattern in patterns:
            match = re.search(pattern, html)
            if match:
                return match.group(1).strip()

        return ''

    def _extract_date(self, html: str) -> str:
        """提取日期"""
        patterns = [
            r'<meta property="og:article:published_time" content="([^"]+)"',
            r'<em id="publish_time"[^>]*>([^<]+)</em>',
        ]

        for pattern in patterns:
            match = re.search(pattern, html)
            if match:
                date_str = match.group(1).strip()
                # 提取日期部分（YYYY-MM-DD）
                date_match = re.search(r'(\d{4}-\d{2}-\d{2})', date_str)
                if date_match:
                    return date_match.group(1)

        return ''

    def _extract_account(self, html: str) -> str:
        """提取公众号名称"""
        patterns = [
            r'<meta property="og:article:author" content="([^"]+)"',
            r'<span class="rich_meta_nickname"[^>]*>([^<]+)</span>',
        ]

        for pattern in patterns:
            match = re.search(pattern, html)
            if match:
                return match.group(1).strip()

        return ''

    def _determine_level(self, account: str, title: str, url: str) -> str:
        """判断级别（市级/区级）"""
        # 市级关键词
        city_keywords = ['市经信', '市科技', '市工信', '市人民政府']

        # 区级关键词
        district_keywords = ['区经信', '区科技', '区工信', '区局']

        # 根据公众号名称判断
        for keyword in district_keywords:
            if keyword in account or keyword in title:
                return '区级'

        for keyword in city_keywords:
            if keyword in account or keyword in title:
                return '市级'

        # 根据标题判断
        if any(kw in title for kw in district_keywords):
            return '区级'

        if any(kw in title for kw in city_keywords):
            return '市级'

        return '市级'

    def _is_within_days(self, date_str: str) -> bool:
        """判断是否在最近N天内"""
        if not date_str:
            return True  # 无日期信息则保留

        try:
            article_date = datetime.strptime(date_str[:10], '%Y-%m-%d')
            cutoff_date = datetime.now() - timedelta(days=self.days)
            return article_date >= cutoff_date
        except (ValueError, TypeError):
            return True


def filter_by_keywords(articles: List[Dict], keywords: List[str]) -> List[Dict]:
    """
    按关键词筛选（宽松模式：包含任一关键词即可）
    如果关键词列表为空，则返回所有文章
    """
    if not keywords:
        return articles

    filtered = []
    for article in articles:
        title = article.get('title', '')
        account = article.get('account', '')

        # 检查标题或公众号是否包含任一关键词
        for keyword in keywords:
            if keyword in title or keyword in account:
                filtered.append(article)
                break
    return filtered


def format_markdown(articles: List[Dict]) -> str:
    """格式化为 Markdown"""
    city_level = [a for a in articles if a.get('level') == '市级']
    district_level = [a for a in articles if a.get('level') == '区级']

    output = []

    if city_level:
        output.append('## 市级政策\n')
        for article in city_level:
            date = article.get('date', '')
            title = article.get('title', '')
            url = article.get('url', '')
            output.append(f'- [{title}]({url}) ({date})\n')

    if district_level:
        output.append('\n## 区级政策\n')
        for article in district_level:
            date = article.get('date', '')
            title = article.get('title', '')
            url = article.get('url', '')
            output.append(f'- [{title}]({url}) ({date})\n')

    return ''.join(output)


def main():
    """主函数"""
    parser = argparse.ArgumentParser(description='微信公众号文章链接收集器')
    parser.add_argument('--urls', required=True, nargs='+', help='文章URL列表')
    parser.add_argument('--days', type=int, default=180, help='最近N天（默认180天，约6个月）')
    parser.add_argument('--keywords', nargs='+',
                       default=['人工智能', '智能体', '政策', '通知', '补贴', '图解', '解读', '申报', '指南', '发展规划', '行动计划', '实施方案', '扶持办法', '资金支持'],
                       help='关键词列表（默认：广泛覆盖政策相关内容）')
    parser.add_argument('--format', choices=['json', 'markdown'], default='markdown',
                       help='输出格式')

    args = parser.parse_args()

    # 收集链接
    print(f"正在收集 {len(args.urls)} 个链接...")
    collector = LinkCollector(args.urls, args.days)
    articles = collector.collect()

    print(f"最近{args.days}天的文章: {len(articles)} 篇")

    # 关键词筛选（宽松模式：包含任一关键词即可）
    filtered = filter_by_keywords(articles, args.keywords)
    print(f"相关文章: {len(filtered)} 篇")

    # 输出
    if args.format == 'json':
        output = json.dumps(filtered, ensure_ascii=False, indent=2)
    else:
        output = format_markdown(filtered)

    print(output)
    return 0


if __name__ == '__main__':
    sys.exit(main())
