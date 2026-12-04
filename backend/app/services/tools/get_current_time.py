"""Return the current date and time - useful for time-sensitive queries."""
from datetime import datetime, timezone, timedelta

SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'get_current_time',
        'description': (
            '获取当前日期和时间(北京时间)。当用户问题涉及"最近"、"今天"、"本月"、'
            '"去年"等相对时间,或需要判断政策/新闻时效性时调用此工具。'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'timezone': {
                    'type': 'string',
                    'description': '时区,默认 Asia/Shanghai (UTC+8)。可选: UTC, Asia/Tokyo 等',
                    'default': 'Asia/Shanghai',
                },
            },
        },
    },
}


async def execute(timezone: str = 'Asia/Shanghai') -> dict:
    tz_map = {
        'Asia/Shanghai': 8, 'Asia/Beijing': 8, 'Asia/Tokyo': 9,
        'UTC': 0, 'America/New_York': -5, 'Europe/London': 0,
    }
    offset = tz_map.get(timezone, 8)
    now = datetime.now(tz=__import__('datetime').timezone(timedelta(hours=offset)))
    weekdays = ['星期一', '星期二', '星期三', '星期四', '星期五', '星期六', '星期日']
    return {
        'timezone': timezone,
        'iso': now.isoformat(),
        'date': now.strftime('%Y-%m-%d'),
        'time': now.strftime('%H:%M:%S'),
        'weekday': weekdays[now.weekday()],
        'human': now.strftime('%Y年%m月%d日 %H:%M'),
        'year': now.year,
        'month': now.month,
        'day': now.day,
    }
