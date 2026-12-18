"""Parallel, source-backed curriculum and admission research for a named program."""
import asyncio
import json
import re
import time
from urllib.parse import urlparse
from sqlalchemy.exc import SQLAlchemyError
from agents.research import school_website_host
from tools.research_session import history_table
from tools.planning import effective_profile


def course_excerpt(text):
    # Require a named course in a curriculum statement. A document heading alone carries no facts.
    for match in re.finditer(r'(?:课程[，,]?\s*(?:主要包括|包括|包含|有|为|设置为|设置[：:]|[：:])|(?:开设|开授|主修)(?:课程)?|培养方案列出|课程名称[：:])'
                             r'[：:\s]*([^。；;\n]{2,500})', text):
        for value in re.split(r'[、，,]|以及', match[1]):
            title = value.strip('《》“”「」 \t')
            if not 2 <= len(title) <= 40:
                continue
            if re.search(r'附件|详见|点击|查看|下载|参见|如下|另行|通知|待定|待核实|待完善|公示|公布|请见|本页'
                         r'|提供|旨在|培养学生|本专业|该专业|每学期|相关课程|通识课程|专业课程|必修课程|选修课程'
                         r'|为准|按规定|待补充|以实际|若干|若需|详询|未列', title):
                continue
            prefix = re.search(r'[^。；;\n]{0,30}$', text[:match.start()])[0]
            return (prefix + match[0]).strip()
    return ''


class ProgramResearchFlow:
    async def schedule_program_research(self, args):
        if self.execution.get('program_tasks') or self.has_pending_subtasks() or self.history_candidate_id:
            raise ValueError('已有调查正在执行或已限定历史候选')
        profile = effective_profile(self.state).get('basic_info', {})
        province = args['province'] or profile.get('province')
        if not province:
            raise ValueError('请先确认招生省份')
        program = {**args, 'province': province, 'subject_type': args['subject_type'] or (
            profile.get('subject_type') if province == profile.get('province') else '') or ''}
        if self.authorized and (province != profile.get('province') or program['subject_type'] != profile.get('subject_type')):
            raise ValueError('制表必须使用已确认的省份和科类')
        scope = self.confirmed_candidate_sources()
        if scope:
            for candidate in self.known_candidates([int(cid) for cid in scope]):
                if (candidate['university_name'], candidate['major_name']) != (program['school'], program['major']):
                    raise ValueError('调查范围必须与已确认的院校专业一致')
        tasks = {}
        for role, goal in [('major_research', '查询培养方案和课程'), ('admissions', '查询历史录取')]:
            delegation = await self.execute('coordinator', 'delegate_task', {
                'agent': role, 'goal': f"{program['school']} {program['major']} {goal}", 'background': True})
            sid = delegation['subtask_id']
            self.execution.setdefault('parallel_tasks', {})[sid] = {
                'delegation': {**delegation, 'program': program}, 'cursor': {'role': role, 'phase': 'model'}}
            tasks[role] = sid
        self.execution['program_tasks'] = tasks
        self.execution['course_optional'] = self.authorized and args['course_optional']
        return {'ok': True, 'subtasks': tasks}

    async def program_tool(self, role, name, args):
        owner = self.parent or self
        started = time.monotonic()
        owner.tool_calls += 1
        step_id = f"{self.delegation['subtask_id']}_{name}_{owner.tool_calls}"
        ok = False
        try:
            result = await self.invoke_tool(role, name, args, step_id)
            ok = result.get('ok', True)
            return result
        finally:
            owner.execution['metrics'].append({'step_id': step_id, 'role': role, 'kind': 'tool',
                'name': name, 'ok': ok, 'duration_ms': (time.monotonic() - started) * 1000})

    async def collect_program_report(self, program):
        role = self.delegation['agent']
        school, major = program['school'], program['major']
        if role == 'admissions':
            result = await self.program_tool(role, 'query_candidates', {'school': school, 'major': major, 'limit': 45})
            candidates = result.get('candidates', []) if result.get('ok') else []
            if not candidates or result.get('next_offset') is not None:
                return {'status': 'failed', 'error': '未取得完整的匹配历史记录'}
            args = {'findings': history_table(candidates, []), 'candidate_ids': [c['candidate_id'] for c in candidates],
                    'missing': ['历史记录仅供参考，目标年度资格与计划待核实']}
        else:
            try:
                host = await asyncio.to_thread(school_website_host, school)
            except SQLAlchemyError:
                host = ''
            queries = [f'{school} {major} 本科课程 培养方案']
            if host:
                queries.append(f'{major} 本科专业介绍 主干课程 site:zsb.{host} site:zs.{host}')
            excerpts, ids, urls = [], [], set()
            for query in queries:
                result = await self.program_tool(role, 'search_sources', {'query': query})
                if not result.get('ok'):
                    break
                for source in result.get('sources', []):
                    url, title, snippet = source.get('url'), source.get('title', ''), source.get('text', '')
                    if not url or url in urls or any(term in title for term in (
                            '继续教育', '成人高等', '硕士', '博士', '研究生', '国际班', '转专业')):
                        continue
                    excerpt = course_excerpt(snippet)
                    if not excerpt or (major not in title and major not in excerpt):
                        continue
                    source_host = urlparse(url).hostname or ''
                    official = host and (source_host == host or source_host.endswith('.' + host))
                    if school not in title + snippet and not official:
                        continue
                    excerpts.append(f"{excerpt}\n来源：{url}")
                    ids.append(source['source_id'])
                    urls.add(url)
                    if len(ids) == 3:
                        break
                if ids:
                    break
            if not ids:
                return {'status': 'failed', 'error': '尚未取得可归属该院校专业的具体课程名称'}
            args = {'findings': '\n\n'.join(excerpts), 'source_ids': ids, 'missing': ['课程摘要及适用年度待核实']}
        return await self.program_tool(role, 'submit_report', args)

    def program_section(self, role):
        sid = self.execution['program_tasks'][role]
        result = self.execution['parallel_tasks'][sid].get('result', {})
        report = self.state['artifacts'].get(result.get('artifact_id'))
        label = '课程' if role == 'major_research' else '历史录取'
        if not report:
            return False, label + '：' + result.get('error', '本轮结束时仍在查询，已停止。')
        source = '来源：本地历史录取库。' if role == 'admissions' else ''
        return True, '\n'.join(filter(None, [label, report['findings'], source, '。'.join(report['missing'])]))

    async def deliver_program_research(self):
        tasks = self.execution['program_tasks']
        required = [tasks['admissions']] if self.execution['course_optional'] else list(tasks.values())
        await self.wait_tasks(required, 'all')
        history_ok, history = self.program_section('admissions')
        course_ok, course = self.program_section('major_research')
        if self.authorized and history_ok and (self.execution['course_optional'] or course_ok):
            aid = self.execution['parallel_tasks'][tasks['admissions']]['result']['artifact_id']
            report = self.current_artifact(aid)
            if self.full_plan_requested():
                self.execution['research_report_id'] = aid
                return await self.deliver_portfolio()
            scope = self.confirmed_candidate_sources()
            if not scope or all(report['candidate_sources'].get(cid) == sid for cid, sid in scope.items()):
                self.delegation = await self.execute('coordinator', 'delegate_task', {
                    'agent': 'planner', 'goal': '根据招生报告生成已授权草案。', 'artifact_ids': [aid]})
                self.delegation['call_id'] = 'program_plan'
                self.execution['planner_candidate_sources'] = scope or report['candidate_sources']
                self.execution['phase'] = 'model'
                self.activate('planner', fresh=True)
                read = await self.program_tool('planner', 'read_artifact', {'artifact_id': aid})
                self.execution.setdefault('observations', {})['planner'] = [{'tool': 'read_artifact', 'result': read}]
                profile = effective_profile(self.state)
                candidates = []
                for candidate in read['candidates']:
                    if str(candidate['candidate_id']) in self.confirmed_candidate_sources():
                        detail = self.qualified_detail(self.state['candidates'][str(candidate['candidate_id'])], profile)
                        candidates.append({**candidate, **{key: detail[key] for key in ('eligibility', 'unverified', 'differences')}})
                approval = next(iter(self.execution['plan_confirmations'].values()))
                brief = {'候选': candidates, '制表请求': approval.get('user_request') or self.user_text}
                if course_ok:
                    brief['课程调查'] = course
                self.execution['history_plan_brief'] = brief
                self.role_messages['planner'].append({'role': 'user', 'content': json.dumps(brief, ensure_ascii=False)})
                self.save_execution()
                return {'next_role': 'continue'}
        status = 'completed' if history_ok and course_ok and not self.authorized else 'insufficient_data'
        self.reply = {'status': status, 'text': '\n\n'.join([history, course] + (['方案未保存。'] if self.authorized else []))}
        self.execution['phase'] = 'done'
        self.save_execution()
        return {'next_role': 'end'}
