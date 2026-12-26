import { Fragment, type ReactNode } from 'react'

/**
 * Минимальный markdown-рендер без внешних зависимостей.
 * Поддерживает абзацы, списки (- / 1.), цитаты >, заголовки ###, **жирный**, *курсив* и `код`.
 * Того, что Агент 4 реально пишет в блоках досье, достаточно — таблицы и картинки в промпте запрещены.
 */
export function Markdown({ text, className }: { text: string; className?: string }) {
  const blocks = parseBlocks(text)
  return <div className={className ? `md ${className}` : 'md'}>{blocks}</div>
}

const INLINE_RE = /(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)/g

function parseInline(line: string, keyBase: string): ReactNode[] {
  const parts = line.split(INLINE_RE).filter((part) => part !== '')
  return parts.map((part, index) => {
    const key = `${keyBase}-${index}`
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return <strong key={key}>{part.slice(2, -2)}</strong>
    }
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
      return <code key={key}>{part.slice(1, -1)}</code>
    }
    if (part.startsWith('*') && part.endsWith('*') && part.length > 2) {
      return <em key={key}>{part.slice(1, -1)}</em>
    }
    return <Fragment key={key}>{part}</Fragment>
  })
}

function isListItem(line: string): { ordered: boolean; body: string } | null {
  const bullet = line.match(/^\s*[-*•]\s+(.*)$/)
  if (bullet) return { ordered: false, body: bullet[1] }
  const ordered = line.match(/^\s*\d+[.)]\s+(.*)$/)
  if (ordered) return { ordered: true, body: ordered[1] }
  return null
}

function parseBlocks(text: string): ReactNode[] {
  const lines = text.replace(/\r\n/g, '\n').split('\n')
  const nodes: ReactNode[] = []
  let paragraph: string[] = []
  let list: { ordered: boolean; items: string[] } | null = null
  let quote: string[] = []

  const flushParagraph = () => {
    if (paragraph.length === 0) return
    const key = `p-${nodes.length}`
    nodes.push(<p key={key}>{parseInline(paragraph.join(' '), key)}</p>)
    paragraph = []
  }
  const flushList = () => {
    if (!list) return
    const key = `l-${nodes.length}`
    const items = list.items.map((item, index) => <li key={`${key}-${index}`}>{parseInline(item, `${key}-${index}`)}</li>)
    nodes.push(list.ordered ? <ol key={key}>{items}</ol> : <ul key={key}>{items}</ul>)
    list = null
  }
  const flushQuote = () => {
    if (quote.length === 0) return
    const key = `q-${nodes.length}`
    nodes.push(
      <blockquote key={key}>
        {quote.map((line, index) => (
          <p key={`${key}-${index}`}>{parseInline(line, `${key}-${index}`)}</p>
        ))}
      </blockquote>,
    )
    quote = []
  }
  const flushAll = () => {
    flushParagraph()
    flushList()
    flushQuote()
  }

  for (const rawLine of lines) {
    const line = rawLine.trimEnd()
    if (line.trim() === '') {
      flushAll()
      continue
    }

    const heading = line.match(/^(#{1,4})\s+(.*)$/)
    if (heading) {
      flushAll()
      const level = Math.min(heading[1].length + 2, 4)
      const key = `h-${nodes.length}`
      const content = parseInline(heading[2], key)
      nodes.push(
        level === 3 ? <h3 key={key}>{content}</h3> : level === 4 ? <h4 key={key}>{content}</h4> : <h5 key={key}>{content}</h5>,
      )
      continue
    }

    if (line.startsWith('>')) {
      flushParagraph()
      flushList()
      quote.push(line.replace(/^>\s?/, ''))
      continue
    }

    const item = isListItem(line)
    if (item) {
      flushParagraph()
      flushQuote()
      if (list && list.ordered !== item.ordered) flushList()
      if (!list) list = { ordered: item.ordered, items: [] }
      list.items.push(item.body)
      continue
    }

    if (list) flushList()
    if (quote.length > 0) flushQuote()
    paragraph.push(line.trim())
  }

  flushAll()
  return nodes
}
