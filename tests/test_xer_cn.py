import asyncio
import json
import os
import sys

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from p6mcp.core.xer import _xer_read_meta


@pytest.mark.parametrize('encoding,name', [
    ('gb18030', '主厂房基础施工'),
    ('utf-8', '安装调试'),
    ('cp1252', 'Béton'),
])
def test_xer_currency_and_task_name(tmp_path, encoding, name):
    path = tmp_path / '施工.xer'
    currency = b'\x80' if encoding == 'gb18030' else '€'.encode(encoding)
    path.write_bytes(b'ERMHDR\t8.4\r\n%T\tCURRTYPE\r\n%F\tid\tsymbol\tcode\r\n%R\t1\t'
                     + currency + b'\tEUR\r\n%T\tTASK\r\n%F\ttask_name\r\n%R\t'
                     + name.encode(encoding) + b'\r\n%E\r\n')
    _, tables, meta = _xer_read_meta(path)
    assert meta['encoding'] == encoding
    assert tables['TASK'][0]['task_name'] == name
    assert tables['CURRTYPE'][0]['symbol'] == '€'


@pytest.mark.slow
def test_cn_plan_over_stdio(p6, tmp_path):
    """Use the public MCP API on a disposable database, including the confirmation gate."""
    server = StdioServerParameters(
        command=sys.executable, args=['-X', 'utf8', '-m', 'p6mcp'],
        env={'P6MCP_CONFIG': os.environ['P6MCP_CONFIG'], 'LOCALAPPDATA': str(tmp_path),
             'P6_SKIP_PROCESS_CHECK': '1', 'P6MCP_TOOL_LANGUAGE': 'en'},
    )
    project = 'DEMO-A'
    items = [
        {'task_code': 'CN010', 'task_name': '主厂房基础施工', 'wbs': 'ENG', 'original_days': 5},
        {'task_code': 'CN020', 'task_name': '基础交付安装', 'type': 'finish_milestone',
         'predecessors': [{'task_code': 'CN010', 'rel_type': 'FS'}]},
    ]

    async def workflow():
        async with stdio_client(server) as streams, ClientSession(*streams) as session:
            await session.initialize()

            async def call(name, **args):
                result = await session.call_tool(name, args)
                assert not result.is_error, result.content[0].text
                body = result.structured_content or json.loads(result.content[0].text)
                return body.get('result', body)

            tools = {t.name: t for t in (await session.list_tools()).tools}
            assert 'dry_run' in tools['p6_add_activities'].input_schema['properties']
            assert 'encoding' in tools['p6_export_xer'].input_schema['properties']
            assert (await call('p6_diagnose'))['settings']['db_path'] == p6.db
            assert (await call('p6_list_projects'))['rows']
            assert (await call('p6_list_wbs', project=project))['rows']
            before = p6.hash()
            preview = await call('p6_add_activities', project=project, items=items, dry_run=True)
            assert preview['dry_run'] and not preview['would_refuse'] and preview['loops'] == 0
            assert p6.hash() == before
            applied = await call('p6_add_activities', project=project, items=items, dry_run=False,
                                 confirmation_token=preview['confirmation_token'])
            assert applied['applied']
            rows = (await call('p6_query_activities', project=project, code_prefix='CN'))['rows']
            assert {r['task_name'] for r in rows} == {item['task_name'] for item in items}
            for mode, expected in [('auto', 'utf-8'), ('gb18030', 'gb18030')]:
                path = str(tmp_path / f'施工计划-{mode}.xer')
                report = await call('p6_export_xer', project=project, path=path, encoding=mode)
                assert report['encoding'] == expected
                assert report['xer_version'] == '25.12'
                inspection = await call('p6_inspect_xer', path=path, db_preview=False)
                assert inspection['encoding'] == expected and not inspection['replacement_chars']
                _, tables, _ = _xer_read_meta(path)
                tasks = {r['task_code']: r for r in tables['TASK']}
                for item in items:
                    assert tasks[item['task_code']]['task_name'] == item['task_name']
                assert any(r['pred_task_id'] == tasks['CN010']['task_id']
                           and r['task_id'] == tasks['CN020']['task_id'] and r['pred_type'] == 'PR_FS'
                           for r in tables['TASKPRED'])

    asyncio.run(workflow())


def test_legacy_export_refuses_lossy_overwrite(p6, tmp_path):
    path = tmp_path / 'old.xer'
    path.write_bytes(b'original')
    p6.apply('p6_add_activities', project='DEMO-A',
             items=[{'task_code': 'CN010', 'task_name': '土建施工', 'original_days': 5}])
    with pytest.raises(UnicodeEncodeError):
        p6.call('p6_export_xer', project='DEMO-A', path=str(path), encoding='cp1252', overwrite=True)
    assert path.read_bytes() == b'original'
