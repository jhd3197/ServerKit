#!/usr/bin/env python3
"""Render all README measurement graphics and tables from reviewed JSON snapshots.

Run with --write after refreshing docs/measurements/*.json; without it, check
that all four language versions match. This validates documentation agreement,
not whether a stored build was rebuilt from the current checkout.
"""

import argparse
from html import escape
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
BEGIN = '<!-- BEGIN GENERATED MEASUREMENTS -->'
END = '<!-- END GENERATED MEASUREMENTS -->'

LABELS = {
    'en': ('Bundled app templates', 'Core route declarations', 'Blueprints',
           'Built JS and CSS · gzip', 'Linked by index.html', 'Other code', 'Measurement details'),
    'es': ('Plantillas de apps incluidas', 'Rutas declaradas', 'Blueprints',
           'JS y CSS compilados · gzip', 'Desde index.html', 'Resto del código', 'Detalles de las mediciones'),
    'pt': ('Templates de apps incluídos', 'Rotas declaradas', 'Blueprints',
           'JS e CSS compilados · gzip', 'Via index.html', 'Demais arquivos', 'Detalhes das medições'),
    'zh-CN': ('内置应用模板', '核心路由声明', '蓝图声明',
              '构建后的 JS 和 CSS · gzip', '由 index.html 引用', '其他代码', '测量详情'),
}


def artwork(source, build, locale):
    """Return localized, standalone SVGs with identical alt text in Markdown."""
    templates, routes, blueprints, code, linked, other, _ = LABELS[locale]

    def fmt(value, spec=','):
        result = format(value, spec)
        return result.translate(str.maketrans(',.', '.,')) if locale in ('es', 'pt') else result

    def mb(size):
        return fmt(size / 1_000_000, '.2f') + ' MB'

    def card(name, title, number, rows, accent, graphic):
        alt = ' · '.join(f'{label} {value}' for label, value in [(title, number), *rows])
        labels = []
        for i, (label, value) in enumerate(rows):
            y = 170 + i * 28
            labels.append(f'<text x="24" y="{y}" fill="#b4bdcc">{escape(label)}</text>')
            labels.append(f'<text x="376" y="{y}" text-anchor="end" font-weight="600">{value}</text>')
        # The two-bar server glyph follows ServerKitLogo.jsx.
        svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="400" height="220" viewBox="0 0 400 220" role="img" aria-labelledby="title" lang="{locale}">
<title id="title">{escape(alt)}</title>
<rect x=".5" y=".5" width="399" height="219" rx="14" fill="#101218" stroke="#2c313b"/>
<g transform="translate(352 19)" fill="none" stroke="{accent}" stroke-width="2" stroke-linecap="round">
<rect x="2" y="2" width="20" height="8" rx="2"/><rect x="2" y="14" width="20" height="8" rx="2"/>
<path d="M6 6h.01 M6 18h.01"/>
</g>
<g font-family="IBM Plex Sans, Segoe UI, Microsoft YaHei, Arial, sans-serif" font-size="16" fill="#e9ebf0">
<text x="24" y="37" font-size="18" font-weight="600">{escape(title)}</text>
<text x="22" y="109" font-size="62" font-weight="600" fill="{accent}">{number}</text>
{graphic}
{chr(10).join(labels)}
</g>
</svg>
'''
        return f'{name}.{locale}.svg', alt, svg

    total = build['all_code']['gzip_bytes']
    html = build['html_linked_code']['gzip_bytes']
    if not 0 <= html <= total or total == 0:
        raise ValueError('HTML-linked code must be a subset of the build')
    width = 352 * html / total
    return [
        card('catalog', templates, fmt(source['bundled_app_templates']), [
            (routes, fmt(source['core_route_declarations'])),
            (blueprints, fmt(source['core_blueprint_declarations'])),
        ], '#a2abff', '''<g stroke="#8b93ff" fill="none" stroke-width="1.5">
<path d="M249 73l50-19 50 19-50 19Z" fill="#252b54"/>
<path d="M249 84l50 19 50-19 M249 95l50 19 50-19"/>
</g><path d="M24 135H376" stroke="#34394b"/>'''),
        card('build', code, mb(total), [(linked, mb(html)), (other, mb(total - html))],
             '#60d2f6', f'''<rect x="24" y="131" width="352" height="8" rx="4" fill="#444b62"/>
<rect x="24" y="131" width="{width:.2f}" height="8" rx="4" fill="#60d2f6"/>'''),
    ]


def blocks(source, build):
    date = source['measured_at_utc'][:10]
    build_date = build.get('measured_at_utc', date)[:10]
    routes = source['core_route_declarations']
    blueprints = source['core_blueprint_declarations']
    templates = source['bundled_app_templates']
    tests = source['backend_tests_clean_collected']
    if tests is None:
        raise ValueError('Refresh repository.json with --collect-tests before publishing counts')
    total = build['all_code']['gzip_bytes'] / 1_000_000
    en = [
        f'Source inventory **{date}** · Frontend build **{build_date}** · [Definitions and reproduction commands](docs/METRICS.md)',
        f'| **{routes:,}** core route declarations | in **{blueprints}** blueprint declarations under `backend/app/api`; source inventory, excluding extensions |',
        f'| **{templates}** bundled app templates | root-level app YAML files; database extension templates counted separately |',
        f'| **{tests:,}** backend test cases collected | clean-checkout collection; this is not a claim that every case passed or ran |',
        f'| **{total:.2f} MB** total JS/CSS, gzipped | includes lazy chunks, locale bundles and vendor shims; excludes fonts and images |',
        '| **$0** license cost | MIT-licensed, without subscription or seat fees |',
        'The total sums files individually compressed with gzip at level 9; it is not a measured page-load time. RAM usage and image size depend on the build, platform and workload; no universal footprint is claimed.',
    ]
    es = [
        f'Inventario del código **{date}** · Compilación de la interfaz **{build_date}** · [Definiciones y comandos de reproducción](METRICS.md)',
        f'| **{routes:,}** declaraciones de rutas del núcleo | en **{blueprints}** declaraciones de blueprints de `backend/app/api`; inventario del código, sin extensiones |',
        f'| **{templates}** plantillas de apps incluidas | archivos YAML de apps en el directorio raíz; las plantillas de extensiones de bases de datos se cuentan aparte |',
        f'| **{tests:,}** casos de prueba de backend recopilados | recopilación de un checkout limpio; no significa que todos se hayan ejecutado o aprobado |',
        f'| **{total:.2f} MB** de JS/CSS en total, comprimido con gzip | incluye módulos diferidos, idiomas y adaptadores de dependencias; excluye fuentes e imágenes |',
        '| **$0** de licencia | Licencia MIT, sin suscripciones ni tarifas por usuario |',
        'Los valores gzip suman archivos comprimidos por separado a nivel 9; no son tiempos de carga medidos. La RAM y el tamaño de imagen dependen de la compilación, plataforma y carga de trabajo.',
    ]
    pt = [
        f'Inventário do código **{date}** · Compilação da interface **{build_date}** · [Definições e comandos de reprodução](METRICS.md)',
        f'| **{routes:,}** declarações de rotas do núcleo | em **{blueprints}** declarações de blueprints em `backend/app/api`; inventário do código, sem extensões |',
        f'| **{templates}** templates de apps incluídos | arquivos YAML de apps no diretório raiz; templates de extensões de banco são contados separadamente |',
        f'| **{tests:,}** casos de teste de backend coletados | coleta de um checkout limpo; não significa que todos executaram ou passaram |',
        f'| **{total:.2f} MB** de JS/CSS no total, comprimido com gzip | inclui módulos sob demanda, idiomas e adaptadores de dependências; exclui fontes e imagens |',
        '| **$0** de licença | Licença MIT, sem assinaturas ou taxas por usuário |',
        'Os valores gzip somam arquivos comprimidos separadamente no nível 9; não são tempos de carregamento medidos. A RAM e o tamanho da imagem dependem da compilação, plataforma e carga de trabalho.',
    ]
    zh = [
        f'源码清单 **{date}** · 前端构建 **{build_date}** · [定义和复现命令](METRICS.md)',
        f'| **{routes:,}** 个核心路由声明 | 来自 `backend/app/api` 中 **{blueprints}** 个蓝图声明；这是源码清单，不包括扩展 |',
        f'| **{templates}** 个内置应用模板 | 模板目录根层级的应用 YAML 文件；数据库扩展模板另计 |',
        f'| **{tests:,}** 个已收集的后端测试用例 | 基于干净检出的测试收集结果；不代表所有用例均已运行或通过 |',
        f'| **{total:.2f} MB** 全部 JS/CSS 的 gzip 压缩总大小 | 包括按需模块、语言包和依赖适配文件；不含字体和图片 |',
        '| **$0** 许可费用 | MIT 许可证，无订阅或席位费用 |',
        'gzip 数值为各文件分别按级别 9 压缩后的总和，并非实测页面加载时间。内存占用与镜像大小取决于构建、平台和工作负载，不作通用占用保证。',
    ]
    result = {}
    for path, rows in [('README.md', en), ('docs/README.es.md', es), ('docs/README.pt.md', pt), ('docs/README.zh-CN.md', zh)]:
        if path.endswith(('.es.md', '.pt.md')):
            for old, new in [(f'{routes:,}', f'{routes:,}'.replace(',', '.')),
                             (f'{tests:,}', f'{tests:,}'.replace(',', '.')),
                             (f'{total:.2f} MB', f'{total:.2f} MB'.replace('.', ','))]:
                rows = [row.replace(old, new) for row in rows]
        locale = path.split('.')[1] if path.startswith('docs/') else 'en'
        prefix = '' if path.startswith('docs/') else 'docs/'
        images = [
            f'  <img src="{prefix}images/readme/{file}" width="400" alt="{escape(alt)}" />'
            for file, alt, _ in artwork(source, build, locale)
        ]
        result[path] = '\n'.join([
            BEGIN, '<p align="center">', *images, '</p>', '', rows[0], '', '<details>',
            f'<summary>{LABELS[locale][-1]}</summary>', '',
            '| | |', '|---|---|', *rows[1:-1], '', rows[-1], '', '</details>', END,
        ])
    return result


def update(write=False):
    source = json.loads((ROOT / 'docs/measurements/repository.json').read_text(encoding='utf-8'))
    build = json.loads((ROOT / 'docs/measurements/frontend-build.json').read_text(encoding='utf-8'))
    stale = []
    for locale in LABELS:
        for filename, _, svg in artwork(source, build, locale):
            image = ROOT / 'docs/images/readme' / filename
            if not image.exists() or image.read_text(encoding='utf-8') != svg:
                stale.append(str(image.relative_to(ROOT)))
                if write:
                    image.parent.mkdir(parents=True, exist_ok=True)
                    image.write_text(svg, encoding='utf-8', newline='\n')
    for path, block in blocks(source, build).items():
        file = ROOT / path
        original = file.read_text(encoding='utf-8')
        if BEGIN in original:
            result = re.sub(re.escape(BEGIN) + r'.*?' + re.escape(END), lambda _match: block, original, flags=re.S)
        else:
            result, count = re.subn(r'(^## 📊[^\n]*\n\n).*?(\n---\n)', lambda match: match[1] + block + '\n' + match[2], original, count=1, flags=re.S | re.M)
            if count != 1:
                raise ValueError(f'{path}: cannot find the measurements section')
        if result != original:
            stale.append(path)
            if write:
                file.write_text(result, encoding='utf-8')
    if stale and not write:
        raise SystemExit('README measurements are stale: ' + ', '.join(stale))
    print(('Updated' if write else 'Checked') + ' all four README measurement sections and their SVGs.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true')
    update(parser.parse_args().write)
