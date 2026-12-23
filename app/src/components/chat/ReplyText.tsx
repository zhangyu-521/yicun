import { Fragment, type ReactNode } from 'react'

type ParsedBlock = { type: 'p' | 'ul' | 'ol'; lines: string[] }

function inline(text: string): ReactNode[] {
  const nodes: ReactNode[] = []
  const pattern = /\*\*([^*\n]+)\*\*/g
  let cursor = 0
  let match: RegExpExecArray | null
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > cursor) nodes.push(<Fragment key={`t-${cursor}`}>{text.slice(cursor, match.index)}</Fragment>)
    nodes.push(<strong key={`b-${match.index}`}>{match[1]}</strong>)
    cursor = match.index + match[0].length
  }
  if (cursor < text.length) nodes.push(<Fragment key={`t-${cursor}`}>{text.slice(cursor)}</Fragment>)
  return nodes
}

function parse(text: string): ParsedBlock[] {
  const blocks: ParsedBlock[] = []
  let paragraph: string[] = []
  const flushParagraph = () => {
    if (paragraph.length > 0) blocks.push({ type: 'p', lines: paragraph })
    paragraph = []
  }
  for (const rawLine of text.replace(/\r\n?/g, '\n').split('\n')) {
    const line = rawLine.trimEnd()
    if (!line.trim()) {
      flushParagraph()
      continue
    }
    const unordered = /^\s*[-*•]\s+(.+)$/.exec(line)
    const ordered = /^\s*\d+[.、)]\s+(.+)$/.exec(line)
    if (unordered || ordered) {
      flushParagraph()
      const type = unordered ? 'ul' : 'ol'
      const last = blocks[blocks.length - 1]
      if (last && last.type === type) last.lines.push((unordered?.[1] ?? ordered?.[1] ?? '').trim())
      else blocks.push({ type, lines: [(unordered?.[1] ?? ordered?.[1] ?? '').trim()] })
      continue
    }
    paragraph.push(line.trim())
  }
  flushParagraph()
  return blocks
}

/** Renders only paragraphs, bold text and short lists; raw HTML is never interpreted. */
export function ReplyText({ text }: { text: string }) {
  const blocks = parse(text)
  return (
    <div className="reply-text">
      {blocks.map((block, index) => {
        if (block.type === 'p') {
          return <p key={`p-${index}`}>{inline(block.lines.join('\n'))}</p>
        }
        if (block.type === 'ul') {
          return (
            <ul key={`u-${index}`}>
              {block.lines.map((line, lineIndex) => <li key={`${index}-${lineIndex}`}>{inline(line)}</li>)}
            </ul>
          )
        }
        return (
          <ol key={`o-${index}`}>
            {block.lines.map((line, lineIndex) => <li key={`${index}-${lineIndex}`}>{inline(line)}</li>)}
          </ol>
        )
      })}
    </div>
  )
}

export function ReplyNote({ text }: { text: string }) {
  return (
    <div className="reply-note msg-rise" data-testid="reply-note">
      <ReplyText text={text} />
    </div>
  )
}
