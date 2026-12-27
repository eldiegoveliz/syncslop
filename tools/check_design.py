#!/usr/bin/env python3
"""Check the Android app and the dashboard CSS against the measurable rules in DESIGN.md.

Rules checked (Android values are dp/sp, CSS values are px; never convert between them):
  contrast  text tokens >= 4.5:1 on their paper (WCAG 2.2 1.4.3)
  type      font sizes are 13, 15, 17, 20, 28, 56 or 72
  spacing   padding, margin and gap come from the spacing scale
  targets   explicit minimum widths and heights >= 48 (see DockRenderTest for measured targets)

Exit status is 1 when any rule is broken. Run: python3 tools/check_design.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = ROOT / 'peer_dashboard.css'
JAVA = sorted((ROOT / 'android/src').rglob('*.java'))
COLORS = ROOT / 'android/res/values/colors.xml'

# Atlassian's 8-unit scale, plus 1 for hairlines and visually hidden text.
SPACING = {0, 1, 2, 4, 6, 8, 12, 16, 20, 24, 32, 40, 48, 64, 80}
TYPE = {13, 15, 17, 20, 28, 56, 72}
TARGET = 48
TEXT_CONTRAST = 4.5

problems: list[str] = []


def report(path: Path, line: int, rule: str, message: str):
    problems.append(f'{path.relative_to(ROOT)}:{line}: {rule}: {message}')


def line_of(text: str, index: int) -> int:
    return text.count('\n', 0, index) + 1


def luminance(hex_color: str) -> float:
    value = hex_color.lstrip('#')
    channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def css_blocks(text: str):
    """Yield (selector, body, offset of body) for each flat or nested rule."""
    for match in re.finditer(r'([^{}]+)\{([^{}]*)\}', text):
        selector = re.sub(r'/\*.*?\*/', '', match.group(1), flags=re.S).strip()
        yield selector, match.group(2), match.start(2)


def check_contrast(css: str):
    themes: dict[str, dict[str, str]] = {}
    for selector, body, offset in css_blocks(css):
        variables = dict(re.findall(r'--([a-z-]+):\s*(#[0-9a-fA-F]{6})\b', body))
        if variables and selector.startswith(':root'):
            themes[selector] = variables | {'@line': str(line_of(css, offset))}
    light = themes.get(':root', {})
    dark = light | themes.get(':root[data-theme="dark"]', {})
    accents = {name: value for name, value in themes.items() if 'data-accent' in name}
    for label, theme in (('light', light), ('dark', dark)):
        for token in ('ink', 'muted', 'accent'):
            ratio = contrast(theme[token], theme['paper'])
            if ratio < TEXT_CONTRAST:
                report(CSS, int(theme['@line']), 'contrast', f'{label} --{token} {ratio:.2f}:1 on --paper')
    for selector, theme in accents.items():
        paper = dark['paper'] if 'data-theme="dark"' in selector else light['paper']
        ratio = contrast(theme['accent'], paper)
        if ratio < TEXT_CONTRAST:
            report(CSS, int(theme['@line']), 'contrast', f'{selector} accent {ratio:.2f}:1 on paper')
    xml = COLORS.read_text()
    colors = dict(re.findall(r'name="([a-z_]+)">(#[0-9A-Fa-f]{6})<', xml))
    for name, value in colors.items():
        if name.startswith(('paper', 'icon_blue')) and name != 'icon_blue_dark_surface':
            continue
        paper = colors['paper_dark'] if name.endswith('dark_surface') else colors['paper_light']
        ratio = contrast(value, paper)
        if ratio < TEXT_CONTRAST:
            report(COLORS, line_of(xml, xml.index(f'name="{name}"')), 'contrast', f'{name} {ratio:.2f}:1 on paper')


def check_css(css: str):
    for selector, body, offset in css_blocks(css):
        for match in re.finditer(r'font-size:\s*([0-9.]+)px', body):
            if float(match.group(1)) not in TYPE:
                report(CSS, line_of(css, offset + match.start()), 'type', f'{selector}: {match.group(1)}px')
        for match in re.finditer(r'\b(padding|margin|gap|row-gap|column-gap)(-[a-z]+)?:\s*([^;]+)', body):
            for value in re.findall(r'(-?[0-9.]+)px', match.group(3)):
                if abs(float(value)) not in SPACING:
                    report(CSS, line_of(css, offset + match.start()), 'spacing',
                           f'{selector}: {match.group(1)}{match.group(2) or ""} {value}px')
        if re.search(r'\b(button|input|select|summary)\b', selector):
            for match in re.finditer(r'\b(min-height|min-width):\s*([0-9.]+)px', body):
                if float(match.group(2)) < TARGET:
                    report(CSS, line_of(css, offset + match.start()), 'targets', f'{selector}: {match.group(0)}')


DP = r'(?:NativeUi\.)?dp\((?:[^(),]+(?:\([^()]*\))?,\s*)?(-?\d+)\)'


def check_java(path: Path):
    text = path.read_text()
    for match in re.finditer(r'setTextSize\((\d+)\)', text):
        if int(match.group(1)) not in TYPE:
            report(path, line_of(text, match.start()), 'type', f'setTextSize({match.group(1)})')
    for match in re.finditer(r'\.(setPadding|setMargins|setPaddingRelative)\(([^;]*)\);', text):
        for value in re.findall(DP, match.group(2)):
            if abs(int(value)) not in SPACING:
                report(path, line_of(text, match.start()), 'spacing', f'{match.group(1)} dp {value}')
    for match in re.finditer(r'\.(top|bottom|left|right|start|end)Margin\s*=\s*' + DP, text):
        if abs(int(match.group(2))) not in SPACING:
            report(path, line_of(text, match.start()), 'spacing', f'{match.group(1)}Margin dp {match.group(2)}')
    for match in re.finditer(r'(setMin(?:imum)?(?:Width|Height))\(' + DP + r'\)', text):
        if int(match.group(2)) < TARGET:
            report(path, line_of(text, match.start()), 'targets', f'{match.group(1)} dp {match.group(2)}')


def main() -> int:
    css = CSS.read_text()
    check_contrast(css)
    check_css(css)
    for path in JAVA:
        check_java(path)
    for problem in problems:
        print(problem)
    counts = {rule: sum(f': {rule}: ' in p for p in problems) for rule in ('contrast', 'type', 'spacing', 'targets')}
    print('design check:', ', '.join(f'{rule} {count}' for rule, count in counts.items()),
          '— ok' if not problems else '— FAILED', file=sys.stderr)
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
