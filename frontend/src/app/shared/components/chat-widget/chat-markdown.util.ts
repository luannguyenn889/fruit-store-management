/**
 * Module: shared/components/chat-widget/chat-markdown.util.ts
 * Nhiệm vụ: Phân tích cú pháp Markdown cơ bản (heading, danh sách, bảng, in đậm, in nghiêng, code)
 *           thành cấu trúc dữ liệu an toàn để Angular render bằng template (không dùng innerHTML).
 */

export interface InlineRun {
  text: string;
  bold?: boolean;
  italic?: boolean;
  code?: boolean;
}

export type MessageBlock =
  | { type: 'paragraph'; runs: InlineRun[] }
  | { type: 'heading'; level: number; runs: InlineRun[] }
  | { type: 'bullet'; runs: InlineRun[] }
  | { type: 'ordered'; marker: string; runs: InlineRun[] }
  | { type: 'table'; headers: InlineRun[][]; rows: InlineRun[][][] };

export function parseInlineRuns(text: string): InlineRun[] {
  const runs: InlineRun[] = [];
  const tokenRegex = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\n]+\*)/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = tokenRegex.exec(text)) !== null) {
    if (match.index > lastIndex) {
      runs.push({ text: text.slice(lastIndex, match.index) });
    }
    const token = match[0];
    if (token.startsWith('**') && token.endsWith('**')) {
      runs.push({ text: token.slice(2, -2), bold: true });
    } else if (token.startsWith('`') && token.endsWith('`')) {
      runs.push({ text: token.slice(1, -1), code: true });
    } else if (token.startsWith('*') && token.endsWith('*')) {
      runs.push({ text: token.slice(1, -1), italic: true });
    }
    lastIndex = tokenRegex.lastIndex;
  }

  if (lastIndex < text.length) {
    runs.push({ text: text.slice(lastIndex) });
  }
  return runs.length > 0 ? runs : [{ text }];
}

function splitTableRow(line: string): string[] {
  let trimmed = line.trim();
  if (trimmed.startsWith('|')) {
    trimmed = trimmed.slice(1);
  }
  if (trimmed.endsWith('|')) {
    trimmed = trimmed.slice(0, -1);
  }
  return trimmed.split('|').map(cell => cell.trim());
}

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.includes('|') && !trimmed.includes('-')) {
    return false;
  }
  const cells = splitTableRow(trimmed);
  return cells.length > 0 && cells.every(c => /^:?-{2,}:?$/.test(c));
}

export function parseMessageBlocks(raw: string): MessageBlock[] {
  const lines = (raw || '').replace(/\r\n/g, '\n').split('\n');
  const blocks: MessageBlock[] = [];
  let i = 0;

  while (i < lines.length) {
    const trimmed = lines[i].trim();
    if (!trimmed) {
      i += 1;
      continue;
    }

    // Markdown table detection: header line with '|', followed by separator line '|---|'
    if (
      trimmed.includes('|') &&
      i + 1 < lines.length &&
      isTableSeparator(lines[i + 1])
    ) {
      const headerCells = splitTableRow(trimmed);
      const headers = headerCells.map(cell => parseInlineRuns(cell));
      i += 2;
      const rows: InlineRun[][][] = [];
      while (i < lines.length) {
        const rowLine = lines[i].trim();
        if (!rowLine || !rowLine.includes('|')) {
          break;
        }
        const rawCells = splitTableRow(rowLine);
        const normalizedCells = headerCells.map((_, idx) =>
          parseInlineRuns(rawCells[idx] ?? '')
        );
        rows.push(normalizedCells);
        i += 1;
      }
      blocks.push({ type: 'table', headers, rows });
      continue;
    }

    const headingMatch = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (headingMatch) {
      blocks.push({
        type: 'heading',
        level: headingMatch[1].length,
        runs: parseInlineRuns(headingMatch[2])
      });
      i += 1;
      continue;
    }

    const bulletMatch = trimmed.match(/^[-*•]\s+(.+)$/);
    if (bulletMatch) {
      blocks.push({ type: 'bullet', runs: parseInlineRuns(bulletMatch[1]) });
      i += 1;
      continue;
    }

    const orderedMatch = trimmed.match(/^(\d+\.)\s+(.+)$/);
    if (orderedMatch) {
      blocks.push({
        type: 'ordered',
        marker: orderedMatch[1],
        runs: parseInlineRuns(orderedMatch[2])
      });
      i += 1;
      continue;
    }

    blocks.push({ type: 'paragraph', runs: parseInlineRuns(trimmed) });
    i += 1;
  }

  return blocks.length > 0
    ? blocks
    : [{ type: 'paragraph', runs: [{ text: raw }] }];
}
