/** A date and time as every page writes it, without seconds: "Dec 30, 2026, 4:17 AM", in the language of the browser. */
export const stamp = (d: Date) => d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
/** The same for a time in seconds; `none` where there is no time. */
export const stampOf = (t: number | null | undefined, none = '—') => (t ? stamp(new Date(t * 1000)) : none)
