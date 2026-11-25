"""Exercise program research with Qwen, public search and the local history database."""
import argparse
import asyncio
import json
from pathlib import Path
from time import monotonic
from urllib.parse import urlparse

from dotenv import load_dotenv
from agents.runtime import MultiAgentRuntime, new_state
from providers.client import ModelSettings


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', required=True, action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().parents[1] / '.env')
    settings = ModelSettings.from_env()
    if settings.provider != 'qwen':
        parser.error('使用 LLM_PROVIDER=qwen 运行公开资料验收')

    state = new_state()
    state['profile'] = {'basic_info': {'province': '广东', 'subject_type': '物理类'}}
    runtime = MultiAgentRuntime(state, settings=settings, max_calls=4)
    prompt = '我想了解广东工业大学的计算机科学与技术，请同时查本科课程和广东物理类的历年录取，都给出处。只调查。'
    started = monotonic()
    reply = await runtime.run(prompt)
    elapsed = monotonic() - started
    reports = state['artifacts'].values()
    urls = [state['sources'][sid]['url'] for report in reports if report['role'] == 'major_research'
            for sid in report['source_ids']]
    checks = {'completed': reply['status'] == 'completed',
              'cites_school_course': any(url in reply['text'] and (urlparse(url).hostname or '').endswith('.gdut.edu.cn')
                                        for url in urls),
              'course_content': any(term in reply['text'] for term in ('数据结构', '程序设计', '编译原理', '计算机网络')),
              'sourced_history': any(report['role'] == 'admissions' and report['source_ids'] for report in reports)}
    record = {'case': prompt, 'provider': settings.provider, 'model': settings.model, 'checks': checks,
              'duration_seconds': round(elapsed, 3), 'model_calls': runtime.calls, 'public_searches': runtime.searches,
              'reply': reply, 'course_urls': urls}
    output = json.dumps(record, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(output + '\n')
    print(output)
    return 0 if all(checks.values()) else 1


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
