import { useLayoutEffect, useRef, type RefObject } from 'react'

/**
 * A marker that slides over from the entry that was active before. The entry and its content switch at once; only the
 * marker (`::before` of the entry) moves, as a CSS animation, so `prefers-reduced-motion` turns it off like every
 * other one. Tabs slide along one line (`x`), the side bar slides up and down (`y`).
 */
export function useGlide(list: RefObject<HTMLElement | null>, active: string, axis: 'x' | 'y', selector = '.tab.active') {
  const from = useRef<HTMLElement | null>(null)
  useLayoutEffect(() => {
    const el = list.current?.querySelector<HTMLElement>(selector) ?? null
    const old = from.current
    from.current = el
    // measured now, not when it was active: the window may have changed since. A hidden bar has no width.
    if (!el || !old?.isConnected || old === el || !old.offsetWidth || (axis === 'x' && old.offsetTop !== el.offsetTop)) return
    el.style.setProperty('--glide-x', `${axis === 'x' ? old.offsetLeft - el.offsetLeft : 0}px`)
    el.style.setProperty('--glide-y', `${axis === 'y' ? old.offsetTop - el.offsetTop : 0}px`)
    el.style.setProperty('--glide-s', String(axis === 'x' && el.offsetWidth ? old.offsetWidth / el.offsetWidth : 1))
    const stop = () => el.classList.remove('gliding')
    el.classList.add('gliding')
    // not left on: a bar that is hidden and shown again would slide once more
    el.addEventListener('animationend', stop, { once: true })
    return () => { stop(); el.removeEventListener('animationend', stop) }
  }, [list, active, axis, selector])
}

const calm = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

/** A short fade when another page opens. Only the opacity: nothing moves, and the page can be used at once. */
export function usePageFade(page: RefObject<HTMLElement | null>, key: string) {
  const last = useRef(key)
  useLayoutEffect(() => {
    if (last.current === key) return
    last.current = key
    if (!calm()) page.current?.animate?.([{ opacity: 0 }, { opacity: 1 }], { duration: 140, easing: 'ease-out' })
  }, [page, key])
}
