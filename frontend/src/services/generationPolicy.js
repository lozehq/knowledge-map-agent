export function shouldEnableToolsForTemplate(tplType, userEnabled) {
  if (tplType === 'enterprise') return true
  return false
}

export function shouldUseEnterpriseTwoPhase(tplType, cfg = {}) {
  return tplType === 'enterprise' && Array.isArray(cfg?.tools) && cfg.tools.length > 0 && !!cfg?.jobId
}

export function getSearcherMaxToolRounds(tplType) {
  return tplType === 'enterprise' ? 24 : 12
}
