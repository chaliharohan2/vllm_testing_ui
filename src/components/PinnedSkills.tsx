import type { SkillInfo } from '../types'

/** Skills the model has loaded in this chat. ✕ takes one out of the system prompt. */
export function PinnedSkills({
  pinned,
  catalog,
  active,
  onUnpin,
}: {
  pinned: string[]
  catalog: SkillInfo[]
  /** False when the Skills tool is off: pinned skills stay saved but are not sent. */
  active: boolean
  onUnpin: (name: string) => void
}) {
  if (!pinned.length) return null

  return (
    <div className="pinned-skills" role="group" aria-label="Pinned skills">
      <span className="tool-picker-label">Skills</span>
      {pinned.map((name) => {
        const info = catalog.find((skill) => skill.name === name)
        const detail = info ? `${info.description} (about ${info.tokens} tokens)` : 'Not found in the skills folder'
        return (
          <span
            key={name}
            className={`skill-chip ${active ? '' : 'is-inactive'}`}
            title={active ? detail : `${detail}. Turn on the Skills tool to use it.`}
          >
            {name}
            <button type="button" aria-label={`Unpin ${name}`} onClick={() => onUnpin(name)}>
              ×
            </button>
          </span>
        )
      })}
    </div>
  )
}
