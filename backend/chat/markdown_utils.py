"""
Safe Markdown cleaning and validation helpers for AI-generated replies.

Preserves valid Markdown formatting, tables, lists, fenced code blocks, and
inline code spans while fixing common LLM escaping and duplication artifacts.
"""

import re

# Matches an opening or closing fenced code block line (CommonMark style).
_FENCE_OPEN_RE = re.compile(r'^( {0,3})(`{3,}|~{3,})(.*)$')
# Matches ATX headings (# through ######).
_HEADING_RE = re.compile(r'^( {0,3})(#{1,6})(?:[ \t]+(.*?)|([^\s#].*?))?[ \t]*$')
# Matches a heading where the leading hashes were unnecessarily escaped (e.g., \#\# Title).
_ESCAPED_HEADING_RE = re.compile(r'^( {0,3})((?:\\#){1,6})([ \t]+.*|[^\s#].*)?$')
# Matches list or blockquote markers that were unnecessarily escaped at line start.
_ESCAPED_LINE_PREFIX_RE = re.compile(r'^( {0,3})\\([-*+>])([ \t]+)')
_ESCAPED_ORDERED_PREFIX_RE = re.compile(r'^( {0,3})(\d+)\\\.([ \t]+)')
# Matches a GFM table separator cell (e.g., ---, :---, ---:, :---:).
_SEPARATOR_CELL_RE = re.compile(r'^:?-{2,}:?$')
# Matches escaped inline code pairs (e.g., \`code\`).
_ESCAPED_INLINE_CODE_RE = re.compile(r'\\`([^`\n]+?)\\`')
# Matches escaped bold/italic markers (e.g., \*\*bold\*\* or \*italic\*).
_ESCAPED_BOLD_RE = re.compile(r'\\\*\\\*([^\n*]+?)\\\*\\\*')
_ESCAPED_ITALIC_RE = re.compile(r'(?<!\\)\\\*([^\n*]+?)\\\*')
_ESCAPED_BOLD_UNDER_RE = re.compile(r'\\_\\_([^\n_]+?)\\_\\_')
_ESCAPED_INTRAWORD_UNDER_RE = re.compile(r'(?<=\w)\\_(?=\w)')
# Matches an outer markdown/md wrapper fence around an entire reply.
_MARKDOWN_INFO_NAMES = {'markdown', 'md', 'gfm'}


def _make_sentinel(text, label):
    """Return a placeholder prefix guaranteed not to collide with input text."""
    token = f'__MD_{label}_'
    while token in text:
        token = f'_{token}'
    return token


def _unwrap_outer_markdown_fence(text):
    """
    Remove a wrapping ```markdown ... ``` fence ONLY when the entire reply
    is enclosed in that single fence.
    """
    lines = text.split('\n')
    if len(lines) < 3:
        return text

    open_match = _FENCE_OPEN_RE.match(lines[0])
    if not open_match:
        return text

    fence_str = open_match.group(2)
    fence_char = fence_str[0]
    fence_len = len(fence_str)
    info = open_match.group(3).strip().lower()

    if info not in _MARKDOWN_INFO_NAMES:
        return text
    if fence_char == '`' and '`' in open_match.group(3):
        return text

    close_re = re.compile(rf'^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$')
    # Ensure the opening fence closes ONLY on the very last line.
    for index in range(1, len(lines) - 1):
        if close_re.match(lines[index]):
            return text

    if not close_re.match(lines[-1]):
        return text

    return '\n'.join(lines[1:-1]).strip('\n')


def _mask_fenced_code_blocks(text):
    """Replace fenced code blocks with safe placeholders (closing unclosed fences)."""
    sentinel = _make_sentinel(text, 'FENCE')
    blocks = []
    out_lines = []
    lines = text.split('\n')
    i = 0

    while i < len(lines):
        line = lines[i]
        match = _FENCE_OPEN_RE.match(line)
        if not match:
            out_lines.append(line)
            i += 1
            continue

        fence_str = match.group(2)
        fence_char = fence_str[0]
        fence_len = len(fence_str)
        info = match.group(3)
        if fence_char == '`' and '`' in info:
            out_lines.append(line)
            i += 1
            continue

        close_re = re.compile(rf'^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$')
        block_lines = [line]
        i += 1
        closed = False

        while i < len(lines):
            block_lines.append(lines[i])
            if close_re.match(lines[i]):
                closed = True
                i += 1
                break
            i += 1

        if not closed:
            # Auto-close truncated fences so downstream Markdown renderers stay valid.
            block_lines.append(fence_char * fence_len)

        placeholder = f'{sentinel}{len(blocks)}__'
        blocks.append('\n'.join(block_lines))
        out_lines.append(placeholder)

    return '\n'.join(out_lines), blocks, sentinel


def _is_escaped_at(text, index):
    """Return True if the character at index is preceded by an odd number of backslashes."""
    backslashes = 0
    pos = index - 1
    while pos >= 0 and text[pos] == '\\':
        backslashes += 1
        pos -= 1
    return (backslashes % 2) == 1


def _mask_inline_code(text):
    """Replace inline code spans (`...`) with safe placeholders without touching escapes."""
    sentinel = _make_sentinel(text, 'CODE')
    spans = []
    result = []
    i = 0
    length = len(text)

    while i < length:
        if text[i] == '`' and not _is_escaped_at(text, i):
            tick_end = i
            while tick_end < length and text[tick_end] == '`':
                tick_end += 1
            tick_len = tick_end - i

            # Find matching closing run of the exact same length.
            search = tick_end
            close_pos = -1
            while search < length:
                if text[search] == '`' and not _is_escaped_at(text, search):
                    run_end = search
                    while run_end < length and text[run_end] == '`':
                        run_end += 1
                    if run_end - search == tick_len:
                        close_pos = run_end
                        break
                    search = run_end
                else:
                    search += 1

            if close_pos != -1:
                placeholder = f'{sentinel}{len(spans)}__'
                spans.append(text[i:close_pos])
                result.append(placeholder)
                i = close_pos
                continue

            result.append(text[i:tick_end])
            i = tick_end
            continue

        result.append(text[i])
        i += 1

    return ''.join(result), spans, sentinel


def _restore_placeholders(text, items, sentinel):
    """Restore placeholders in reverse order so nested/adjacent tokens stay exact."""
    for index in range(len(items) - 1, -1, -1):
        text = text.replace(f'{sentinel}{index}__', items[index])
    return text


def _split_table_cells(line):
    """Split a Markdown table row into cells on unescaped pipe characters."""
    raw = line.strip()
    if raw.startswith('|'):
        raw = raw[1:]
    if raw.endswith('|') and not _is_escaped_at(raw, len(raw) - 1):
        raw = raw[:-1]

    cells = []
    current = []
    for i, ch in enumerate(raw):
        if ch == '|' and not _is_escaped_at(raw, i):
            cells.append(''.join(current).strip())
            current = []
        else:
            current.append(ch)
    cells.append(''.join(current).strip())
    return cells


def _is_separator_row(line):
    """Return True if a line is a valid GFM table separator row."""
    if '|' not in line and '-' not in line:
        return False
    cells = _split_table_cells(line)
    if not cells:
        return False
    return all(_SEPARATOR_CELL_RE.match(cell.replace(' ', '')) for cell in cells)


def _normalize_separator_cell(cell):
    """Normalize a GFM separator cell to standard alignment dashes."""
    compact = cell.replace(' ', '')
    left = compact.startswith(':')
    right = compact.endswith(':')
    if left and right:
        return ':---:'
    if left:
        return ':---'
    if right:
        return '---:'
    return '---'


def _looks_like_table_row(line):
    stripped = line.strip()
    return '|' in stripped and bool(stripped.replace('|', '').strip())


def _unescape_markdown_line(line):
    """Fix unnecessary backslash escapes on a single non-code Markdown line."""
    # Escaped ATX headings: \#\# Title -> ## Title
    heading_match = _ESCAPED_HEADING_RE.match(line)
    if heading_match:
        indent, hashes, rest = heading_match.groups()
        plain_hashes = hashes.replace('\\', '')
        rest = (rest or '').lstrip()
        if len(plain_hashes) >= 2 or not rest or line.lstrip().startswith('\\# '):
            line = f'{indent}{plain_hashes} {rest}' if rest else f'{indent}{plain_hashes}'

    # Escaped list / blockquote prefixes at line start: \- item -> - item, 1\. item -> 1. item
    line = _ESCAPED_LINE_PREFIX_RE.sub(r'\1\2\3', line)
    line = _ESCAPED_ORDERED_PREFIX_RE.sub(r'\1\2.\3', line)

    # Escaped table row pipes (e.g., \| Col 1 \| Col 2 \|) -> | Col 1 | Col 2 |
    stripped = line.strip()
    if stripped.startswith('\\|') and (stripped.endswith('\\|') or stripped.endswith('|')):
        line = line.replace('\\|', '|')
    elif '\\|' in line and re.match(r'^\s*(?:\\?\|)?\s*:?-{2,}:?\s*\\\|', line):
        line = line.replace('\\|', '|')

    # Escaped emphasis and inline code spans.
    line = _ESCAPED_INLINE_CODE_RE.sub(r'`\1`', line)
    line = _ESCAPED_BOLD_RE.sub(r'**\1**', line)
    line = _ESCAPED_ITALIC_RE.sub(r'*\1*', line)
    line = _ESCAPED_BOLD_UNDER_RE.sub(r'__\1__', line)
    line = _ESCAPED_INTRAWORD_UNDER_RE.sub('_', line)

    return line


def _unescape_literal_newlines(text):
    """Unescape double-escaped \\n sequences while preserving paths like C:\\new_folder."""
    def replace(match):
        start, end = match.span()
        token = match.group(0)
        count = len(token) // 2
        before = text[:start]
        after = text[end:]

        # Skip Windows drive paths such as "C:\new_folder".
        if re.search(r'(?:^|[\s"\'(])[A-Za-z]:$', before):
            return token

        if count >= 2:
            return '\n' * count
        if not after or re.match(r'[ \t]*(?:#|\* |- |\d+\. |\||>|```|~~~|\n)', after):
            return '\n'
        if before and before[-1] in '.!?:*|`':
            return '\n'
        return token

    return re.sub(r'(?<!\\)(?:\\n)+', replace, text)


def _unescape_markdown_artifacts(text):
    """Remove unnecessary AI escaping artifacts outside code blocks and inline code."""
    if '\\n' in text:
        text = _unescape_literal_newlines(text)

    lines = [_unescape_markdown_line(line) for line in text.split('\n')]
    return '\n'.join(lines)


def _normalize_heading_line(line):
    """Ensure clean spacing on ATX heading lines without touching #hashtags."""
    match = _HEADING_RE.match(line)
    if not match:
        return line, False

    indent, hashes, spaced_title, glued_title = match.groups()
    if glued_title is not None:
        # Fix missing space on ##Title..######Title, but leave single-hash #hashtag alone.
        if len(hashes) >= 2:
            return f'{indent}{hashes} {glued_title.strip()}', True
        return line, False

    title = (spaced_title or '').strip()
    return (f'{indent}{hashes} {title}' if title else f'{indent}{hashes}'), True


def _format_table_block(table_lines):
    """Normalize pipe spacing, separator dashes, and row column counts for a GFM table."""
    parsed_rows = [_split_table_cells(row) for row in table_lines]
    if len(parsed_rows) < 2:
        return table_lines

    col_count = len(parsed_rows[0])
    formatted = []

    for row_idx, cells in enumerate(parsed_rows):
        if row_idx == 1:
            sep_cells = [_normalize_separator_cell(c) for c in cells]
            if len(sep_cells) < col_count:
                sep_cells.extend(['---'] * (col_count - len(sep_cells)))
            formatted.append('| ' + ' | '.join(sep_cells) + ' |')
            continue

        padded = list(cells)
        if len(padded) < col_count:
            padded.extend([''] * (col_count - len(padded)))
        formatted.append('| ' + ' | '.join(padded) + ' |')

    return formatted


def _normalize_block_spacing(text):
    """Normalize heading spacing, GFM table blocks, and blank lines."""
    lines = text.split('\n')
    out = []
    i = 0
    total = len(lines)

    while i < total:
        line = lines[i].rstrip(' \t')

        # Detect a GFM table block (header + separator + 0 or more body rows).
        if (
            i + 1 < total
            and _looks_like_table_row(line)
            and _is_separator_row(lines[i + 1].rstrip(' \t'))
        ):
            table_lines = [line, lines[i + 1].rstrip(' \t')]
            i += 2
            while i < total and _looks_like_table_row(lines[i].rstrip(' \t')):
                table_lines.append(lines[i].rstrip(' \t'))
                i += 1

            if out and out[-1] != '':
                out.append('')
            out.extend(_format_table_block(table_lines))
            if i < total and lines[i].strip() != '':
                out.append('')
            continue

        normalized_line, is_heading = _normalize_heading_line(line)
        if is_heading:
            if out and out[-1] != '':
                out.append('')
            out.append(normalized_line)
            # Ensure a blank line after a heading when followed by content.
            if i + 1 < total and lines[i + 1].strip() != '':
                _, next_is_heading = _normalize_heading_line(lines[i + 1].rstrip(' \t'))
                if not next_is_heading:
                    out.append('')
            i += 1
            continue

        out.append(normalized_line)
        i += 1

    return '\n'.join(out)


def _normalize_section_key(title):
    """Normalize a heading title for duplicate comparison."""
    return re.sub(r'\s+', ' ', title.strip().rstrip(':')).lower()


def _normalize_body_for_dedup(lines):
    """Normalize section body lines for exact duplicate detection."""
    return '\n'.join(line.strip() for line in lines).strip()


def _remove_duplicate_sections(text):
    """
    Remove duplicate Markdown sections when heading level, normalized title,
    parent context, and body content match an earlier section identically.

    Also collapses consecutive identical empty headings.
    """
    lines = text.split('\n')
    sections = []
    preamble = []
    current = None

    for line in lines:
        normalized, is_heading = _normalize_heading_line(line)
        if is_heading:
            match = _HEADING_RE.match(normalized)
            level = len(match.group(2))
            title = (match.group(3) or '').strip()
            if current is not None:
                sections.append(current)
            current = {'level': level, 'title': title, 'heading_line': normalized, 'body': []}
        elif current is not None:
            current['body'].append(line)
        else:
            preamble.append(line)

    if current is not None:
        sections.append(current)

    if len(sections) < 2:
        return text

    seen_non_empty = set()
    heading_stack = []
    kept = []

    for idx, section in enumerate(sections):
        level = section['level']
        title_key = _normalize_section_key(section['title'])
        body_key = _normalize_body_for_dedup(section['body'])

        while heading_stack and heading_stack[-1][0] >= level:
            heading_stack.pop()
        parent_path = tuple(item[1] for item in heading_stack)

        # Skip consecutive identical empty headings (e.g. "## Epics\n\n## Epics\n...").
        if not body_key and idx + 1 < len(sections):
            next_sec = sections[idx + 1]
            if (
                next_sec['level'] == level
                and _normalize_section_key(next_sec['title']) == title_key
            ):
                continue

        signature = (parent_path, level, title_key, body_key)
        if body_key and signature in seen_non_empty:
            continue

        if body_key:
            seen_non_empty.add(signature)

        kept.append(section)
        heading_stack.append((level, title_key))

    result_lines = list(preamble)
    for section in kept:
        if result_lines and result_lines[-1] != '':
            result_lines.append('')
        result_lines.append(section['heading_line'])
        result_lines.extend(section['body'])

    return '\n'.join(result_lines)


def _collapse_blank_lines(text):
    """Collapse 3+ consecutive newlines down to a single blank line."""
    return re.sub(r'\n{3,}', '\n\n', text).strip()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def clean_markdown(text):
    """
    Safely clean and normalize AI-generated Markdown without breaking valid
    formatting, tables, lists, inline code, or fenced code blocks.
    """
    if not text:
        return ''

    cleaned = str(text).replace('\r\n', '\n').replace('\r', '\n').strip()
    if not cleaned:
        return ''

    cleaned = _unwrap_outer_markdown_fence(cleaned)

    # Protect fenced code blocks and inline code spans before any text cleanup.
    cleaned, fenced_blocks, fence_sentinel = _mask_fenced_code_blocks(cleaned)
    cleaned, inline_spans, code_sentinel = _mask_inline_code(cleaned)

    cleaned = _unescape_markdown_artifacts(cleaned)
    cleaned = _normalize_block_spacing(cleaned)
    cleaned = _remove_duplicate_sections(cleaned)
    cleaned = _collapse_blank_lines(cleaned)

    # Restore code verbatim.
    cleaned = _restore_placeholders(cleaned, inline_spans, code_sentinel)
    cleaned = _restore_placeholders(cleaned, fenced_blocks, fence_sentinel)
    return cleaned


def validate_markdown(text):
    """
    Validate Markdown structure without mutating it.

    Returns (is_valid: bool, issues: list[str]).
    """
    issues = []
    if not text or not str(text).strip():
        return True, issues

    normalized = str(text).replace('\r\n', '\n').replace('\r', '\n')
    lines = normalized.split('\n')

    # 1. Check balanced fenced code blocks and mask them for remaining checks.
    in_fence = False
    fence_char = ''
    fence_len = 0
    visible_lines = []

    for line_no, line in enumerate(lines, start=1):
        if not in_fence:
            match = _FENCE_OPEN_RE.match(line)
            if match:
                fence_str = match.group(2)
                info = match.group(3)
                if not (fence_str[0] == '`' and '`' in info):
                    in_fence = True
                    fence_char = fence_str[0]
                    fence_len = len(fence_str)
                    continue
            visible_lines.append((line_no, line))
        else:
            close_re = re.compile(rf'^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$')
            if close_re.match(line):
                in_fence = False
                fence_char = ''
                fence_len = 0

    if in_fence:
        issues.append('Unclosed fenced code block detected.')

    # 2. Check heading spacing, escaped markers, table column consistency, and duplicates.
    i = 0
    sections = []
    current = None

    while i < len(visible_lines):
        line_no, raw_line = visible_lines[i]
        line, _, _ = _mask_inline_code(raw_line)
        stripped = line.strip()

        escaped_heading = _ESCAPED_HEADING_RE.match(line)
        if escaped_heading:
            plain_hashes = escaped_heading.group(2).replace('\\', '')
            rest = (escaped_heading.group(3) or '').lstrip()
            if len(plain_hashes) >= 2 or not rest or stripped.startswith('\\# '):
                issues.append(f'Line {line_no}: escaped heading marker found.')
        elif _ESCAPED_LINE_PREFIX_RE.match(line) or _ESCAPED_ORDERED_PREFIX_RE.match(line):
            issues.append(f'Line {line_no}: escaped list or blockquote marker found.')
        elif stripped.startswith('\\|') and (stripped.endswith('\\|') or stripped.endswith('|')):
            issues.append(f'Line {line_no}: escaped table pipe delimiter found.')

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            hashes = heading_match.group(2)
            glued_title = heading_match.group(4)
            if glued_title is not None and len(hashes) >= 2:
                issues.append(f'Line {line_no}: missing space after heading hashes.')
            else:
                if current is not None:
                    sections.append(current)
                current = {
                    'level': len(hashes),
                    'title': _normalize_section_key(heading_match.group(3) or ''),
                    'body': [],
                }
        elif current is not None:
            current['body'].append(raw_line)

        # Table structure validation (mask inline code so `a | b` does not split cells).
        if i + 1 < len(visible_lines):
            next_masked, _, _ = _mask_inline_code(visible_lines[i + 1][1])
            if _looks_like_table_row(line) and _is_separator_row(next_masked):
                header_cols = len(_split_table_cells(line))
                sep_cols = len(_split_table_cells(next_masked))
                if sep_cols != header_cols:
                    issues.append(
                        f'Line {visible_lines[i + 1][0]}: table separator has {sep_cols} columns '
                        f'but header has {header_cols}.'
                    )
                if current is not None:
                    current['body'].append(visible_lines[i + 1][1])
                i += 2
                while i < len(visible_lines):
                    row_no, row_raw = visible_lines[i]
                    row_masked, _, _ = _mask_inline_code(row_raw)
                    if not _looks_like_table_row(row_masked):
                        break
                    row_cols = len(_split_table_cells(row_masked))
                    if row_cols != header_cols:
                        issues.append(
                            f'Line {row_no}: table row has {row_cols} columns '
                            f'but header has {header_cols}.'
                        )
                    if current is not None:
                        current['body'].append(row_raw)
                    i += 1
                continue

        i += 1

    if current is not None:
        sections.append(current)

    # 3. Check duplicate sections with identical parent path, heading, and body.
    seen = set()
    heading_stack = []
    for idx, section in enumerate(sections):
        level = section['level']
        title = section['title']
        body = _normalize_body_for_dedup(section['body'])
        while heading_stack and heading_stack[-1][0] >= level:
            heading_stack.pop()
        parent_path = tuple(item[1] for item in heading_stack)

        if not body and idx + 1 < len(sections):
            nxt = sections[idx + 1]
            if nxt['level'] == level and nxt['title'] == title:
                issues.append(f'Duplicate consecutive empty heading: "{title}".')

        sig = (parent_path, level, title, body)
        if body and sig in seen:
            issues.append(f'Duplicate section detected: "{title}".')
        elif body:
            seen.add(sig)
        heading_stack.append((level, title))

    return (len(issues) == 0), issues
