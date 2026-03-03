import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'

const DOUYIN_HOST_PATTERN = /(^|\.)live\.douyin\.com$/i
const TIMESTAMP_PATTERN = /^\[(\d{2}):(\d{2})\]\s*(.*)$/
const ROOM_ALIAS_STORAGE_KEY = 'live_qc_room_alias_map_v1'
const SLOT_DATETIME_PATTERN = /(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})/g
const HMS_PATTERN = /\b(\d{2}):(\d{2}):(\d{2})\b/g

const QUALITY_STYLE = {
  合格: {
    cardBorder: 'border-emerald-500/80',
    badge: 'bg-emerald-500/20 text-emerald-100 ring-1 ring-emerald-400/30',
    label: '合格',
    cardTone: 'timeline-pass',
    nodeTone: 'node-pass',
    metaTone: 'strong',
    alertLabel: '',
  },
  关注: {
    cardBorder: 'border-amber-500/80',
    badge: 'bg-amber-500/20 text-amber-100 ring-1 ring-amber-400/30',
    label: '关注',
    cardTone: 'timeline-watch',
    nodeTone: 'node-watch',
    metaTone: 'warn',
    alertLabel: '关注',
  },
  异常: {
    cardBorder: 'border-rose-500/85',
    badge: 'bg-rose-500/20 text-rose-100 ring-1 ring-rose-400/30',
    label: '异常/偷懒',
    cardTone: 'timeline-abnormal',
    nodeTone: 'node-abnormal',
    metaTone: 'danger',
    alertLabel: '异常',
  },
}

function formatDateTime(value) {
  if (!value) {
    return '--'
  }
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) {
    return String(value)
  }
  return parsed.toLocaleString('zh-CN', { hour12: false })
}

function normalizeConclusion(raw) {
  if (!raw) {
    return '异常'
  }
  if (raw.includes('合格')) {
    return '合格'
  }
  if (raw.includes('关注')) {
    return '关注'
  }
  return '异常'
}

function parseDouyinTarget(raw) {
  if (!raw.trim()) {
    return { ok: false, reason: '请输入直播链接。' }
  }

  let parsed
  try {
    parsed = new URL(raw.trim())
  } catch {
    return { ok: false, reason: '链接格式错误，请输入完整 https:// 链接。' }
  }

  if (!['http:', 'https:'].includes(parsed.protocol)) {
    return { ok: false, reason: '仅支持 http/https 链接。' }
  }

  if (!DOUYIN_HOST_PATTERN.test(parsed.hostname)) {
    return { ok: false, reason: '当前仅支持 live.douyin.com 链接。' }
  }

  const pathRoomId = parsed.pathname.split('/').filter(Boolean).find((chunk) => /^\d+$/.test(chunk))
  const queryRoomId = parsed.searchParams.get('room_id')
  const roomId = pathRoomId || queryRoomId

  if (!roomId || !/^\d+$/.test(roomId)) {
    return { ok: false, reason: '未识别到房间号，请检查链接是否完整。' }
  }

  return {
    ok: true,
    normalizedUrl: parsed.toString(),
    roomId,
  }
}

function parseWindowsInput(raw) {
  return raw
    .split(/[,\n]/g)
    .map((item) => item.trim())
    .filter(Boolean)
}

function makeLocalDate(year, month, day, hour, minute, second) {
  return new Date(Number(year), Number(month) - 1, Number(day), Number(hour), Number(minute), Number(second), 0)
}

function parseSchedulePreviewFromLogs(logs) {
  if (!Array.isArray(logs) || logs.length === 0) {
    return null
  }

  for (let idx = logs.length - 1; idx >= 0; idx -= 1) {
    const line = String(logs[idx] || '').trim()
    if (!line) {
      continue
    }

    const dtMatches = [...line.matchAll(SLOT_DATETIME_PATTERN)]
    const hmsMatches = [...line.matchAll(HMS_PATTERN)]
    if (dtMatches.length < 2 && hmsMatches.length === 0) {
      continue
    }

    let windowStart = null
    let windowEnd = null
    if (dtMatches.length >= 2) {
      const [a] = dtMatches
      const [b] = dtMatches.slice(1)
      windowStart = makeLocalDate(a[1], a[2], a[3], a[4], a[5], a[6])
      windowEnd = makeLocalDate(b[1], b[2], b[3], b[4], b[5], b[6])
    }

    const triggerTimes = []
    for (const match of hmsMatches) {
      let trigger = null
      if (windowStart) {
        trigger = makeLocalDate(
          windowStart.getFullYear(),
          windowStart.getMonth() + 1,
          windowStart.getDate(),
          match[1],
          match[2],
          match[3]
        )
        if (windowEnd && trigger < windowStart && windowEnd > windowStart) {
          trigger = new Date(trigger.getTime() + 24 * 60 * 60 * 1000)
        }
      } else {
        const now = new Date()
        trigger = makeLocalDate(now.getFullYear(), now.getMonth() + 1, now.getDate(), match[1], match[2], match[3])
      }
      triggerTimes.push(trigger)
    }

    triggerTimes.sort((a, b) => a.getTime() - b.getTime())
    const nowTs = Date.now()
    const pending = triggerTimes.filter((item) => item.getTime() >= nowTs)

    return {
      windowStart,
      windowEnd,
      triggerTimes,
      pendingTimes: pending,
      nextTime: pending[0] || null,
      sourceLine: line,
    }
  }

  return null
}

function LineIcon({ name, className = '' }) {
  const cls = className ? `icon-line ${className}` : 'icon-line'
  if (name === 'control') {
    return (
      <svg viewBox="0 0 24 24" className={cls} aria-hidden="true">
        <path d="M4 6h9" />
        <path d="M17 6h3" />
        <path d="M4 12h3" />
        <path d="M11 12h9" />
        <path d="M4 18h13" />
        <path d="M21 18h-1" />
        <circle cx="15" cy="6" r="2" />
        <circle cx="9" cy="12" r="2" />
        <circle cx="19" cy="18" r="2" />
      </svg>
    )
  }
  if (name === 'engine') {
    return (
      <svg viewBox="0 0 24 24" className={cls} aria-hidden="true">
        <rect x="3" y="7" width="18" height="10" rx="2" />
        <path d="M7 7V4" />
        <path d="M12 7V4" />
        <path d="M17 7V4" />
        <path d="M7 17v3" />
        <path d="M12 17v3" />
        <path d="M17 17v3" />
        <path d="M9 12h6" />
      </svg>
    )
  }
  if (name === 'timeline') {
    return (
      <svg viewBox="0 0 24 24" className={cls} aria-hidden="true">
        <path d="M12 3v18" />
        <circle cx="12" cy="6" r="2.2" />
        <circle cx="12" cy="12" r="2.2" />
        <circle cx="12" cy="18" r="2.2" />
      </svg>
    )
  }
  if (name === 'play') {
    return (
      <svg viewBox="0 0 24 24" className={cls} aria-hidden="true">
        <path d="M8 5.5v13l10-6.5z" />
      </svg>
    )
  }
  if (name === 'stop') {
    return (
      <svg viewBox="0 0 24 24" className={cls} aria-hidden="true">
        <rect x="7" y="7" width="10" height="10" rx="1.5" />
      </svg>
    )
  }
  if (name === 'bolt') {
    return (
      <svg viewBox="0 0 24 24" className={cls} aria-hidden="true">
        <path d="M13 2L6 13h5l-1 9 8-12h-5z" />
      </svg>
    )
  }
  if (name === 'alert') {
    return (
      <svg viewBox="0 0 24 24" className={cls} aria-hidden="true">
        <path d="M12 4l9 16H3z" />
        <path d="M12 9v5" />
        <path d="M12 17h.01" />
      </svg>
    )
  }
  return (
    <svg viewBox="0 0 24 24" className={cls} aria-hidden="true">
      <circle cx="12" cy="12" r="7" />
    </svg>
  )
}

function App() {
  const [urlInput, setUrlInput] = useState(
    'https://live.douyin.com/551376557926?room_id=7611747069209414406&enter_from_merge=web_share_link'
  )
  const [intervalMinutes, setIntervalMinutes] = useState(30)
  const [checksPerInterval, setChecksPerInterval] = useState(2)
  const [clipMinutes, setClipMinutes] = useState(3)
  const [directory, setDirectory] = useState('E:\\直播质检报告\\')
  const [roomNameInput, setRoomNameInput] = useState('')
  const [roomAliasMap, setRoomAliasMap] = useState(() => {
    try {
      const raw = localStorage.getItem(ROOM_ALIAS_STORAGE_KEY)
      if (!raw) {
        return {}
      }
      const parsed = JSON.parse(raw)
      return parsed && typeof parsed === 'object' ? parsed : {}
    } catch {
      return {}
    }
  })
  const [dailyWindowsInput, setDailyWindowsInput] = useState('12:00-14:00, 18:00-20:00')
  const [enableWindows, setEnableWindows] = useState(false)
  const [diskInfo, setDiskInfo] = useState({ totalGb: 0, freeGb: 0, freePercent: 0, path: 'E:' })
  const [running, setRunning] = useState(false)
  const [backendHealth, setBackendHealth] = useState('idle')
  const [pendingTasks, setPendingTasks] = useState(0)
  const [timeline, setTimeline] = useState([])
  const [expandedMap, setExpandedMap] = useState({})
  const [anchorInfo, setAnchorInfo] = useState(null)
  const [anchorLoading, setAnchorLoading] = useState(false)
  const [anchorMessage, setAnchorMessage] = useState('')
  const [statusMessage, setStatusMessage] = useState('系统待机。')
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [isRunOnceSubmitting, setIsRunOnceSubmitting] = useState(false)
  const [monitorRootDir, setMonitorRootDir] = useState(directory)
  const [recentLogs, setRecentLogs] = useState([])
  const [isXlViewport, setIsXlViewport] = useState(() => (typeof window === 'undefined' ? true : window.innerWidth >= 1280))
  const [pairedHeights, setPairedHeights] = useState({})

  const videoRefs = useRef({})
  const videoFramePaneRefs = useRef({})
  const parsedTarget = useMemo(() => parseDouyinTarget(urlInput), [urlInput])
  const roomAliasItems = useMemo(
    () =>
      Object.entries(roomAliasMap)
        .map(([roomId, roomName]) => ({ roomId, roomName: String(roomName || '') }))
        .filter((item) => item.roomId && item.roomName)
        .sort((a, b) => b.roomId.localeCompare(a.roomId)),
    [roomAliasMap]
  )
  const isDiskAlert = diskInfo.freePercent < 10
  const backendBusy = running || backendHealth === 'run_once_running'
  const canStopNow = running

  const scheduleSentence = `每 ${intervalMinutes} 分钟抽查 ${checksPerInterval} 次，每次 ${clipMinutes} 分钟`
  const canStart = parsedTarget.ok && !isDiskAlert && !isSubmitting && !isRunOnceSubmitting && !backendBusy
  const backendPillTone =
    backendHealth === 'running'
      ? 'ok'
      : backendHealth === 'run_once_running'
        ? 'warn'
        : backendHealth === 'offline' || backendHealth === 'error'
          ? 'danger'
          : 'idle'
  const backendStatusLabel =
    backendHealth === 'running'
      ? '巡检引擎在线'
      : backendHealth === 'run_once_running'
        ? '立即巡检执行中'
        : backendHealth === 'offline'
          ? '后端离线'
          : backendHealth === 'error'
            ? '后台异常'
            : '待机中'
  const backendDotTone =
    backendHealth === 'running'
      ? 'running'
      : backendHealth === 'run_once_running'
        ? 'once'
        : backendHealth === 'offline' || backendHealth === 'error'
          ? 'error'
          : 'idle'
  const statusTone = useMemo(() => {
    const text = String(statusMessage || '')
    if (
      backendPillTone === 'danger' ||
      /失败|异常|错误|离线|占位|未连接|中断|不可用/.test(text)
    ) {
      return 'danger'
    }
    if (
      backendPillTone === 'warn' ||
      isSubmitting ||
      isRunOnceSubmitting ||
      /执行中|处理中|等待|排队|进行中|提交/.test(text)
    ) {
      return 'warn'
    }
    if (backendPillTone === 'ok' || /启动|完成|通过|成功|正常|已执行/.test(text)) {
      return 'ok'
    }
    return 'neutral'
  }, [backendPillTone, statusMessage, isSubmitting, isRunOnceSubmitting])
  const queueTone = pendingTasks >= 10 ? 'danger' : pendingTasks >= 4 ? 'warn' : ''
  const latestTone = timeline.length === 0 && backendBusy ? 'warn' : ''
  const storageTone = isDiskAlert ? 'danger' : diskInfo.freePercent < 20 ? 'warn' : ''
  const schedulePreview = useMemo(() => parseSchedulePreviewFromLogs(recentLogs), [recentLogs])
  const pendingTriggerTimes = schedulePreview?.pendingTimes ?? []
  const nextTriggerTime = schedulePreview?.nextTime ?? null
  const timelineStats = useMemo(() => {
    let pass = 0
    let watch = 0
    let abnormal = 0
    for (const item of timeline) {
      if (item.conclusionKey === '合格') {
        pass += 1
      } else if (item.conclusionKey === '关注') {
        watch += 1
      } else {
        abnormal += 1
      }
    }
    return { pass, watch, abnormal }
  }, [timeline])
  const recalcPairedHeights = useCallback(() => {
    if (!isXlViewport) {
      setPairedHeights({})
      return
    }
    const next = {}
    for (const item of timeline) {
      const key = String(item.id)
      const pane = videoFramePaneRefs.current[key]
      if (!pane) {
        continue
      }
      next[key] = Math.ceil(pane.getBoundingClientRect().height)
    }
    setPairedHeights((prev) => {
      const prevKeys = Object.keys(prev)
      const nextKeys = Object.keys(next)
      if (prevKeys.length === nextKeys.length && nextKeys.every((key) => prev[key] === next[key])) {
        return prev
      }
      return next
    })
  }, [isXlViewport, timeline])

  const buildMonitorPayload = useCallback(
    () => ({
      streamUrl: parsedTarget.normalizedUrl,
      rootDir: directory,
      intervalMinutes,
      checksPerInterval,
      clipMinutes,
      roomName: roomNameInput.trim(),
      enableWindows,
      dailyWindows: parseWindowsInput(dailyWindowsInput),
      dateWindows: {},
    }),
    [parsedTarget.normalizedUrl, directory, intervalMinutes, checksPerInterval, clipMinutes, roomNameInput, enableWindows, dailyWindowsInput]
  )

  const fetchStatus = useCallback(async () => {
    try {
      const response = await fetch('/api/monitor/status')
      if (!response.ok) {
        throw new Error(`monitor status ${response.status}`)
      }
      const data = await response.json()
      setRunning(Boolean(data.running))
      setBackendHealth(data.backendState || (data.running ? 'running' : 'idle'))
      setPendingTasks(Number(data.pendingTasks || 0))
      setMonitorRootDir(data.rootDir || directory)
      setRecentLogs(Array.isArray(data.recentLogs) ? data.recentLogs.slice(-20) : [])
      if (data.lastMessage) {
        setStatusMessage(data.lastMessage)
      }
    } catch {
      setBackendHealth('offline')
      setStatusMessage('后端未连接，请先启动 dashboard_api.py')
    }
  }, [directory])

  const fetchTimeline = useCallback(async () => {
    try {
      const root = directory || monitorRootDir
      const response = await fetch(`/api/inspections?limit=24&root_dir=${encodeURIComponent(root)}`)
      if (!response.ok) {
        throw new Error(`inspections ${response.status}`)
      }
      const data = await response.json()
      const items = Array.isArray(data.items) ? data.items : []
      setTimeline(
        items.map((item) => ({
          ...item,
          conclusionKey: normalizeConclusion(item.conclusion),
        }))
      )
    } catch {
      setTimeline([])
    }
  }, [directory, monitorRootDir])

  useEffect(() => {
    const onResize = () => {
      setIsXlViewport(window.innerWidth >= 1280)
    }
    onResize()
    window.addEventListener('resize', onResize)
    return () => {
      window.removeEventListener('resize', onResize)
    }
  }, [])

  useEffect(() => {
    if (!isXlViewport) {
      setPairedHeights({})
      return
    }

    const raf = requestAnimationFrame(recalcPairedHeights)
    if (typeof ResizeObserver === 'undefined') {
      return () => cancelAnimationFrame(raf)
    }

    const observer = new ResizeObserver(() => {
      recalcPairedHeights()
    })
    for (const item of timeline) {
      const key = String(item.id)
      const pane = videoFramePaneRefs.current[key]
      if (pane) {
        observer.observe(pane)
      }
    }

    return () => {
      cancelAnimationFrame(raf)
      observer.disconnect()
    }
  }, [timeline, expandedMap, isXlViewport, recalcPairedHeights])

  useEffect(() => {
    fetchStatus()
    fetchTimeline()
    const statusIntervalMs = backendHealth === 'run_once_running' ? 800 : 3000
    const timelineIntervalMs = backendHealth === 'run_once_running' ? 3000 : 8000
    const timer = setInterval(fetchStatus, statusIntervalMs)
    const timelineTimer = setInterval(fetchTimeline, timelineIntervalMs)
    return () => {
      clearInterval(timer)
      clearInterval(timelineTimer)
    }
  }, [fetchStatus, fetchTimeline, backendHealth])

  useEffect(() => {
    let cancelled = false
    async function refreshDisk() {
      try {
        const response = await fetch(`/api/system/disk?path=${encodeURIComponent(directory)}`)
        if (!response.ok) {
          throw new Error(`disk ${response.status}`)
        }
        const data = await response.json()
        if (!cancelled) {
          setDiskInfo({
            totalGb: Number(data.totalGb ?? 0),
            freeGb: Number(data.freeGb ?? 0),
            freePercent: Number(data.freePercent ?? 0),
            path: String(data.path ?? 'E:'),
          })
        }
      } catch {
        if (!cancelled) {
          setDiskInfo((prev) => ({ ...prev, freePercent: prev.freePercent || 15 }))
        }
      }
    }
    refreshDisk()
    const timer = setInterval(refreshDisk, 10000)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [directory])

  useEffect(() => {
    if (!parsedTarget.ok) {
      setAnchorInfo(null)
      setAnchorMessage(parsedTarget.reason)
      return
    }

    let cancelled = false
    setAnchorLoading(true)
    setAnchorMessage('正在锁定直播目标...')

    const timer = setTimeout(async () => {
      try {
        const response = await fetch(`/api/anchor/preview?room_id=${parsedTarget.roomId}`)
        if (!response.ok) {
          throw new Error(`preview ${response.status}`)
        }
        const payload = await response.json()
        if (!cancelled) {
          setAnchorInfo({
            nickname: payload.nickname || `主播 ${parsedTarget.roomId.slice(-4)}`,
            avatar: payload.avatar || '',
            roomId: parsedTarget.roomId,
          })
          setAnchorMessage('已锁定监控目标。')
          setAnchorLoading(false)
        }
      } catch {
        if (!cancelled) {
          setAnchorInfo({
            nickname: `主播 ${parsedTarget.roomId.slice(-4)}`,
            avatar: `https://api.dicebear.com/9.x/thumbs/svg?seed=${parsedTarget.roomId}`,
            roomId: parsedTarget.roomId,
          })
          setAnchorMessage('目标已锁定（接口未返回头像，使用本地兜底）。')
          setAnchorLoading(false)
        }
      }
    }, 350)

    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [parsedTarget])

  useEffect(() => {
    try {
      localStorage.setItem(ROOM_ALIAS_STORAGE_KEY, JSON.stringify(roomAliasMap))
    } catch {
      // Ignore localStorage write errors in restricted browser contexts.
    }
  }, [roomAliasMap])

  useEffect(() => {
    if (!parsedTarget.ok) {
      return
    }
    const mappedName = roomAliasMap[parsedTarget.roomId] || ''
    setRoomNameInput(String(mappedName))
  }, [parsedTarget.ok, parsedTarget.roomId, roomAliasMap])

  const pickDirectory = async () => {
    try {
      const response = await fetch('/api/system/pick-directory', { method: 'POST' })
      const payload = await response.json()
      if (!response.ok || !payload.ok) {
        setStatusMessage(payload.detail || '系统目录选择器不可用，请手动输入路径。')
        return
      }
      setDirectory(payload.path)
      const source = payload.source ? `（来源：${payload.source}）` : ''
      setStatusMessage(`已切换目录：${payload.path}${source}`)
    } catch {
      setStatusMessage('目录选择失败，请手动输入绝对路径。')
    }
  }

  const saveRoomAlias = () => {
    if (!parsedTarget.ok) {
      setStatusMessage('请先输入有效的抖音直播链接。')
      return
    }
    const cleanName = roomNameInput.trim()
    if (!cleanName) {
      setStatusMessage('请先填写直播间名称后再保存。')
      return
    }
    setRoomAliasMap((prev) => ({
      ...prev,
      [parsedTarget.roomId]: cleanName,
    }))
    setStatusMessage(`已保存直播间名称映射：${parsedTarget.roomId} -> ${cleanName}`)
  }

  const removeRoomAlias = (roomId) => {
    setRoomAliasMap((prev) => {
      const next = { ...prev }
      delete next[roomId]
      return next
    })
    if (parsedTarget.ok && parsedTarget.roomId === roomId) {
      setRoomNameInput('')
    }
    setStatusMessage(`已删除映射：${roomId}`)
  }

  const copyRecentLogs = async () => {
    if (!recentLogs.length) {
      setStatusMessage('暂无可复制日志。')
      return
    }

    const payload = [
      `time=${new Date().toLocaleString('zh-CN', { hour12: false })}`,
      `backendState=${backendHealth}`,
      `rootDir=${monitorRootDir || directory}`,
      '---logs---',
      ...recentLogs,
    ].join('\n')

    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(payload)
      } else {
        const textarea = document.createElement('textarea')
        textarea.value = payload
        textarea.style.position = 'fixed'
        textarea.style.left = '-9999px'
        document.body.appendChild(textarea)
        textarea.focus()
        textarea.select()
        const ok = document.execCommand('copy')
        document.body.removeChild(textarea)
        if (!ok) {
          throw new Error('浏览器未允许复制')
        }
      }
      setStatusMessage('运行日志已复制到剪贴板。')
    } catch {
      setStatusMessage('日志复制失败，请检查浏览器复制权限。')
    }
  }

  const startMonitor = async () => {
    if (!parsedTarget.ok) {
      setStatusMessage(parsedTarget.reason)
      return
    }

    const payload = buildMonitorPayload()
    if (enableWindows && payload.dailyWindows.length === 0) {
      setStatusMessage('已启用时间窗口，但未填写窗口内容。')
      return
    }

    setIsSubmitting(true)
    try {
      const response = await fetch('/api/monitor/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
      if (!response.ok) {
        const detail = await response.json().catch(() => ({}))
        throw new Error(detail.detail || `start failed ${response.status}`)
      }

      await fetchStatus()
      await fetchTimeline()
      setStatusMessage('监控任务已启动。')
    } catch (err) {
      setStatusMessage(`启动失败：${err.message}`)
    } finally {
      setIsSubmitting(false)
    }
  }

  const runOnceNow = async () => {
    if (!parsedTarget.ok) {
      setStatusMessage(parsedTarget.reason)
      return
    }
    if (backendBusy) {
      setStatusMessage('当前任务运行中，请先等待结束或停止后再执行“立即一次”。')
      return
    }

    setIsRunOnceSubmitting(true)
    setStatusMessage('已提交立即巡检任务，后台执行中...')
    try {
      const payload = buildMonitorPayload()
      const response = await fetch('/api/monitor/run-once', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          streamUrl: payload.streamUrl,
          rootDir: payload.rootDir,
          intervalMinutes: payload.intervalMinutes,
          checksPerInterval: payload.checksPerInterval,
          clipMinutes: payload.clipMinutes,
          roomName: payload.roomName,
        }),
      })
      const data = await response.json().catch(() => ({}))
      if (!response.ok) {
        throw new Error(data.detail || `run-once failed ${response.status}`)
      }

      await fetchTimeline()
      await fetchStatus()
      const tail = Array.isArray(data.outputTail) && data.outputTail.length > 0 ? data.outputTail[data.outputTail.length - 1] : ''
      const latest = data.latestInspection || null
      const stage = data.runStage || ''
      const hint = data.failureHint || tail || ''
      if (stage === 'execution_failed') {
        setStatusMessage(`立即巡检执行失败（前置环境或参数问题）。${hint ? ` 原因：${hint}` : ''}`)
      } else if (stage === 'no_artifact') {
        setStatusMessage(`立即巡检已结束，但未产出新报告。${hint ? ` 线索：${hint}` : ''}`)
      } else if (latest?.isPlaceholderVideo) {
        const captureReason = latest.captureStatus || '详见报告抓流状态段落。'
        const installHint = captureReason.includes('未检测到')
          ? ' 请先在后端执行一次工具链安装，再重试。'
          : ''
        setStatusMessage(`立即巡检已执行，但抓流失败，生成了占位视频。原因：${captureReason}${installHint}`)
      } else if (data.ok) {
        setStatusMessage(`已完成一次立即巡检。${tail ? ` ${tail}` : ''}`)
      } else {
        setStatusMessage(`立即巡检完成，但返回码异常。${hint ? ` 原因：${hint}` : '请查看日志。'}`)
      }
    } catch (err) {
      setStatusMessage(`立即巡检失败：${err.message}`)
    } finally {
      setIsRunOnceSubmitting(false)
    }
  }

  const stopMonitor = async () => {
    setIsSubmitting(true)
    try {
      const response = await fetch('/api/monitor/stop', { method: 'POST' })
      if (!response.ok) {
        throw new Error(`stop failed ${response.status}`)
      }
      await fetchStatus()
      setStatusMessage('监控任务已停止。')
    } catch (err) {
      setStatusMessage(`停止失败：${err.message}`)
    } finally {
      setIsSubmitting(false)
    }
  }

  const onToggleMonitor = () => {
    if (canStopNow) {
      stopMonitor()
    } else {
      startMonitor()
    }
  }

  const toggleAccordion = (id) => {
    setExpandedMap((prev) => ({ ...prev, [id]: !prev[id] }))
  }

  const jumpToTimestamp = (id, seconds) => {
    const player = videoRefs.current[id]
    if (!player) {
      return
    }
    player.currentTime = seconds
    player.play().catch(() => undefined)
  }

  return (
    <div className="qc-app relative min-h-screen overflow-hidden text-slate-100">
      <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(circle_at_14%_18%,rgba(92,199,255,0.22),transparent_40%),radial-gradient(circle_at_92%_10%,rgba(255,180,92,0.18),transparent_36%),radial-gradient(circle_at_83%_90%,rgba(61,216,159,0.12),transparent_42%)]" />

      <div className="qc-shell relative mx-auto px-4 pb-12 pt-7 md:px-8 md:pt-8">
        <header className="panel panel-hero mb-6 p-5 backdrop-blur-xl md:p-7">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div>
              <p className="text-xs uppercase tracking-[0.3em] text-sky-200/85">Live QC Dashboard</p>
              <h1 className="title-main mt-2 text-3xl font-semibold text-slate-100 md:text-4xl">
                抖音直播智能巡检控制台
              </h1>
              <p className="mt-3 max-w-3xl text-sm text-slate-300/90 md:text-base">
                前端可直接驱动后端监控：输入 URL、配置策略、设置目录，然后一键启动巡检并查看时间线结果。
              </p>
              <div className="mt-4 flex flex-wrap gap-2">
                <span className="hero-tag">
                  <span className="hero-tag-dot" />
                  实时巡检
                </span>
                <span className="hero-tag">
                  <span className="hero-tag-dot" />
                  多窗口策略
                </span>
                <span className="hero-tag">
                  <span className="hero-tag-dot" />
                  逐字稿回溯
                </span>
              </div>
              <nav className="quick-nav mt-3" aria-label="区域快速跳转">
                <a href="#section-control" className="quick-link">
                  <LineIcon name="control" />
                  控制中心
                </a>
                <a href="#section-engine" className="quick-link">
                  <LineIcon name="engine" />
                  引擎状态
                </a>
                <a href="#section-timeline" className="quick-link">
                  <LineIcon name="timeline" />
                  时间线
                </a>
              </nav>
            </div>

            <div className="hero-actions flex flex-wrap gap-3">
              <button
                type="button"
                onClick={runOnceNow}
                disabled={!parsedTarget.ok || isDiskAlert || isRunOnceSubmitting || isSubmitting || backendBusy}
                className="btn btn-secondary rounded-2xl px-5 py-4 text-sm font-semibold disabled:cursor-not-allowed disabled:border-slate-700 disabled:bg-slate-700/80 disabled:text-slate-400"
              >
                <span className="inline-flex items-center gap-2">
                  <LineIcon name="bolt" />
                  {isRunOnceSubmitting || backendHealth === 'run_once_running' ? '执行任务中...' : '立即执行一次'}
                </span>
              </button>

              <button
                type="button"
                onClick={onToggleMonitor}
                disabled={!canStopNow && !canStart}
                className={`btn group relative min-w-[220px] overflow-hidden rounded-2xl px-6 py-4 text-sm font-semibold tracking-wide transition ${
                  canStopNow
                    ? 'btn-danger'
                    : 'btn-primary disabled:cursor-not-allowed disabled:border-slate-700 disabled:bg-slate-700/80 disabled:text-slate-400 disabled:shadow-none'
                }`}
              >
                <span className={`${canStopNow ? 'absolute inset-0 animate-ripple bg-rose-300/25' : 'hidden'}`} />
                <span className={`${canStopNow ? 'animate-breathe' : ''} relative z-10`}>
                  <span className="inline-flex items-center gap-2">
                    <LineIcon name={canStopNow ? 'stop' : 'play'} />
                    {running ? '正在巡检中... 点击停止' : isSubmitting ? '处理中...' : '开始监控'}
                  </span>
                </span>
              </button>
            </div>
          </div>
          <div className="kpi-grid mt-5">
            <div className={`kpi-card ${backendPillTone === 'warn' ? 'warn' : backendPillTone === 'danger' ? 'danger' : ''}`}>
              <p className="kpi-label">Engine</p>
              <p className="kpi-value">
                <span className={`health-dot ${backendDotTone}`} />
                {backendStatusLabel}
              </p>
              <p className="kpi-meta">状态码: {backendHealth.toUpperCase()}</p>
            </div>
            <div className={`kpi-card ${queueTone}`}>
              <p className="kpi-label">Queue</p>
              <p className="kpi-value num-font">{pendingTasks} 个待处理任务</p>
              <p className="kpi-meta">实时队列深度</p>
            </div>
            <div className={`kpi-card ${latestTone}`}>
              <p className="kpi-label">Latest</p>
              <p className="kpi-value num-font">{timeline.length > 0 ? formatDateTime(timeline[0].time) : '--'}</p>
              <p className="kpi-meta">最近一次巡检时间</p>
            </div>
            <div className={`kpi-card ${storageTone}`}>
              <p className="kpi-label">Storage</p>
              <p className="kpi-value num-font">
                {diskInfo.freeGb.toFixed(1)} GB / {diskInfo.totalGb.toFixed(0)} GB
              </p>
              <p className={`kpi-meta num-font ${isDiskAlert ? 'text-rose-300' : ''}`}>剩余 {diskInfo.freePercent.toFixed(1)}%</p>
            </div>
          </div>
          <div className="meta-row mt-3">
            <span className="meta-chip strong">合格 {timelineStats.pass}</span>
            <span className="meta-chip warn">关注 {timelineStats.watch}</span>
            <span className="meta-chip danger">异常 {timelineStats.abnormal}</span>
            <span className="meta-chip">总卡片 {timeline.length}</span>
          </div>
          <p className={`status-banner ${statusTone} mt-3 px-3 py-2 text-sm text-slate-200`}>{statusMessage}</p>
        </header>

        <section className="grid gap-6 xl:grid-cols-[minmax(0,1.618fr)_minmax(0,1fr)]">
          <article id="section-control" className="panel p-5 backdrop-blur-xl md:p-6">
            <div className="section-head section-head-sticky mb-5 flex items-center justify-between">
              <div>
                <p className="section-kicker">Control Center</p>
                <h2 className="section-title mt-1 flex items-center gap-2">
                  <span className="icon-badge">
                    <LineIcon name="control" />
                    <span className="icon-code">01</span>
                  </span>
                  区域一：控制中心
                </h2>
              </div>
              <span className="pill px-3 py-1 text-xs text-sky-100">
                Input
              </span>
            </div>

            <div className="grid gap-5 xl:grid-cols-2">
              <div className="xl:col-span-2">
                <label className="mb-2 block text-sm font-medium text-stone-200">抖音直播间 URL</label>
                  <input
                    value={urlInput}
                    onChange={(event) => setUrlInput(event.target.value)}
                    placeholder="https://live.douyin.com/..."
                    className={`input-base w-full px-4 py-3 text-sm ${
                      parsedTarget.ok
                        ? 'border-emerald-400/60'
                        : 'border-rose-400/60'
                    }`}
                  />
                <p className={`mt-2 text-xs ${parsedTarget.ok ? 'text-emerald-300' : 'text-rose-300'}`}>
                  {parsedTarget.ok
                    ? `链接校验通过，已提取房间号：${parsedTarget.roomId}`
                    : parsedTarget.reason}
                </p>

                <div className="subpanel mt-3 flex flex-wrap items-center gap-3 px-3 py-3">
                  <div className="h-11 w-11 overflow-hidden rounded-full border border-white/15 bg-stone-800">
                    {anchorInfo ? (
                      <img src={anchorInfo.avatar} alt="主播头像" className="h-full w-full object-cover" />
                    ) : (
                      <div className="grid h-full w-full place-items-center text-xs text-stone-400">N/A</div>
                    )}
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium text-stone-100">
                      {anchorLoading ? '正在加载主播信息...' : anchorInfo?.nickname || '未锁定主播'}
                    </p>
                    <p className="truncate text-xs text-stone-400">{anchorMessage}</p>
                  </div>
                  {anchorInfo && (
                      <span className="rounded-lg border border-emerald-400/35 bg-emerald-500/15 px-2.5 py-1 text-xs text-emerald-200">
                        room_id: {anchorInfo.roomId}
                      </span>
                    )}
                  </div>
              </div>

              <div className="subpanel space-y-3 p-4">
                <label className="block text-sm font-medium text-stone-200">直播间名称（可手动维护多个映射）</label>
                <div className="flex flex-col gap-3 sm:flex-row">
                  <input
                    value={roomNameInput}
                    onChange={(event) => setRoomNameInput(event.target.value)}
                    placeholder="例如：女装A场 / 家电夜场"
                    className="input-base flex-1 px-4 py-3 text-sm"
                  />
                  <button
                    type="button"
                    onClick={saveRoomAlias}
                    disabled={!parsedTarget.ok || !roomNameInput.trim()}
                    className="rounded-xl border border-sky-300/40 bg-sky-400/10 px-4 py-3 text-sm text-sky-100 transition hover:bg-sky-400/20 disabled:cursor-not-allowed disabled:border-stone-600 disabled:bg-stone-700 disabled:text-stone-400"
                  >
                    保存映射
                  </button>
                </div>
                <p className="text-xs text-stone-400">
                  当前链接房间号：{parsedTarget.ok ? parsedTarget.roomId : '--'}。保存后，后续切回该房间会自动带出名称。
                </p>
                <div className="scroll-pane max-h-32 space-y-2 overflow-y-auto rounded-xl border border-white/10 bg-black/30 p-2">
                  {roomAliasItems.length === 0 ? (
                    <p className="px-2 py-1 text-xs text-stone-500">尚未保存直播间名称映射。</p>
                  ) : (
                    roomAliasItems.slice(0, 20).map((item) => (
                      <div key={item.roomId} className="flex items-center justify-between gap-2 rounded-lg bg-black/35 px-2 py-1.5 text-xs">
                        <div className="min-w-0">
                          <p className="truncate text-stone-200">{item.roomName}</p>
                          <p className="truncate text-stone-500">{item.roomId}</p>
                        </div>
                        <button
                          type="button"
                          onClick={() => removeRoomAlias(item.roomId)}
                          className="rounded-md border border-rose-400/35 bg-rose-500/15 px-2 py-1 text-rose-200 hover:bg-rose-500/25"
                        >
                          删除
                        </button>
                      </div>
                    ))
                  )}
                </div>
              </div>

              <div className="subpanel space-y-4 p-4">
                <div>
                  <div className="mb-2 flex items-center justify-between text-sm">
                    <span>抓取间隔</span>
                    <span className="num-font font-medium text-cyan-200">{intervalMinutes} 分钟</span>
                  </div>
                  <input
                    type="range"
                    min={5}
                    max={120}
                    step={5}
                    value={intervalMinutes}
                    onChange={(event) => setIntervalMinutes(Number(event.target.value))}
                    className="slider w-full accent-sky-400"
                  />
                </div>

                <div>
                  <div className="mb-2 flex items-center justify-between text-sm">
                    <span>每周期抽检次数</span>
                    <span className="num-font font-medium text-cyan-200">{checksPerInterval} 次</span>
                  </div>
                  <input
                    type="range"
                    min={1}
                    max={6}
                    step={1}
                    value={checksPerInterval}
                    onChange={(event) => setChecksPerInterval(Number(event.target.value))}
                    className="slider w-full accent-sky-400"
                  />
                </div>

                <div>
                  <div className="mb-2 flex items-center justify-between text-sm">
                    <span>单次录制时长</span>
                    <span className="num-font font-medium text-cyan-200">{clipMinutes} 分钟</span>
                  </div>
                  <input
                    type="range"
                    min={1}
                    max={10}
                    step={1}
                    value={clipMinutes}
                    onChange={(event) => setClipMinutes(Number(event.target.value))}
                    className="slider w-full accent-sky-400"
                  />
                </div>

                <label className="flex items-center gap-2 text-sm text-stone-200">
                  <input
                    type="checkbox"
                    checked={enableWindows}
                    onChange={(event) => setEnableWindows(event.target.checked)}
                    className="h-4 w-4 accent-sky-400"
                  />
                  启用时间窗口（窗口外自动等待）
                </label>
                {enableWindows && (
                  <input
                    value={dailyWindowsInput}
                    onChange={(event) => setDailyWindowsInput(event.target.value)}
                    placeholder="12:00-14:00, 18:00-20:00"
                    className="input-base w-full px-3 py-2 text-sm"
                  />
                )}

                <p className="rounded-xl border border-sky-400/25 bg-sky-500/10 px-3 py-2 text-sm text-sky-100">
                  当前策略：{scheduleSentence}
                </p>
              </div>

              <div className="space-y-3 xl:col-span-2">
                <label className="block text-sm font-medium text-stone-200">文件存放路径</label>
                <div className="flex flex-col gap-3 sm:flex-row">
                  <input
                    value={directory}
                    onChange={(event) => setDirectory(event.target.value)}
                    placeholder="E:\\直播质检报告\\"
                    className="input-base flex-1 px-4 py-3 text-sm"
                  />
                  <button
                    type="button"
                    onClick={pickDirectory}
                    className="rounded-xl border border-sky-300/40 bg-sky-400/10 px-4 py-3 text-sm text-sky-100 transition hover:bg-sky-400/20"
                  >
                    选择目录
                  </button>
                </div>

                <div
                  className={`rounded-xl border px-4 py-3 ${
                    isDiskAlert
                      ? 'disk-alert border-rose-400/60 bg-rose-500/20 text-rose-100'
                      : 'border-emerald-400/25 bg-emerald-500/10 text-emerald-100'
                  }`}
                >
                  <p className="text-sm font-medium">
                    {diskInfo.path} 盘剩余 {diskInfo.freeGb.toFixed(1)} GB / {diskInfo.totalGb.toFixed(0)} GB (
                    <span className="num-font">{diskInfo.freePercent.toFixed(1)}%</span>)
                  </p>
                  <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-black/25">
                    <div
                      className={`h-full rounded-full transition-all ${
                        isDiskAlert ? 'bg-rose-400' : 'bg-emerald-400'
                      }`}
                      style={{ width: `${Math.min(100, Math.max(0, diskInfo.freePercent))}%` }}
                    />
                  </div>
                  <p className={`mt-2 text-xs ${isDiskAlert ? 'text-rose-100' : 'text-emerald-100/90'}`}>
                    {isDiskAlert
                      ? '容量预警：剩余空间低于 10%，建议立刻清理或切换磁盘。'
                      : '磁盘容量状态正常。'}
                  </p>
                </div>
              </div>
            </div>
          </article>

          <aside id="section-engine" className="panel p-5 backdrop-blur-xl md:p-6">
            <div className="section-head section-head-sticky mb-5 flex items-center justify-between">
              <div>
                <p className="section-kicker">Engine Status</p>
                <h2 className="section-title mt-1 flex items-center gap-2">
                  <span className="icon-badge">
                    <LineIcon name="engine" />
                    <span className="icon-code">02</span>
                  </span>
                  区域二：引擎状态
                </h2>
              </div>
              <span className={`status-pill ${backendPillTone}`}>
                {backendHealth.toUpperCase()}
              </span>
            </div>

            <div className="space-y-4">
              <div className="subpanel p-4">
                <p className="text-xs uppercase tracking-[0.2em] text-stone-400">待分析任务队列</p>
                <p className="num-font mt-2 text-4xl font-semibold text-sky-200">{pendingTasks}</p>
                <p className="mt-2 text-xs text-stone-300">实时统计后台等待 AI 分析的任务数量</p>
              </div>

              <div className="subpanel p-4">
                <p className="text-xs uppercase tracking-[0.2em] text-stone-400">后台运行状态</p>
                <div className="mt-2 flex items-center gap-2">
                  <span
                    className={`h-2.5 w-2.5 rounded-full ${
                      backendHealth === 'running'
                        ? 'bg-emerald-400 animate-pulse'
                        : backendHealth === 'run_once_running'
                          ? 'bg-amber-300 animate-pulse'
                        : backendHealth === 'offline'
                          ? 'bg-rose-400'
                          : backendHealth === 'error'
                            ? 'bg-rose-400'
                          : 'bg-stone-500'
                    }`}
                  />
                  <p className="text-sm font-medium text-stone-100">
                    {backendHealth === 'running'
                      ? '巡检引擎在线'
                      : backendHealth === 'run_once_running'
                        ? '正在执行立即巡检'
                      : backendHealth === 'offline'
                        ? '后端离线'
                        : backendHealth === 'error'
                          ? '后台异常，请查看日志'
                          : '引擎未启动'}
                  </p>
                </div>
                <p className="mt-2 text-xs text-stone-300">当前输出目录：{monitorRootDir || directory}</p>
                <p className="mt-1 text-xs text-stone-400">当前直播间名称：{roomNameInput.trim() || '未设置'}</p>
              </div>

              <div className="subpanel p-4">
                <p className="text-xs uppercase tracking-[0.2em] text-stone-400">本周期执行预告</p>
                {backendHealth === 'running' ? (
                  <>
                    <p className="mt-2 text-sm text-stone-200">
                      下一次执行：
                      <span className="num-font ml-2 text-sky-200">
                        {nextTriggerTime ? formatDateTime(nextTriggerTime.toISOString()) : '等待生成中'}
                      </span>
                    </p>
                    <p className="mt-2 text-xs text-stone-400">
                      当前周期：
                      {schedulePreview?.windowStart && schedulePreview?.windowEnd
                        ? ` ${formatDateTime(schedulePreview.windowStart.toISOString())} ~ ${formatDateTime(schedulePreview.windowEnd.toISOString())}`
                        : ' 暂无'}
                    </p>
                    <div className="mt-2 flex flex-wrap gap-2">
                      {pendingTriggerTimes.length > 0 ? (
                        pendingTriggerTimes.map((item, idx) => (
                          <span key={`${item.toISOString()}-${idx}`} className="meta-chip">
                            {item.toLocaleTimeString('zh-CN', { hour12: false })}
                          </span>
                        ))
                      ) : (
                        <span className="text-xs text-stone-500">本周期暂无剩余触发点</span>
                      )}
                    </div>
                  </>
                ) : (
                  <p className="mt-2 text-xs text-stone-500">监控未运行时不显示执行预告。</p>
                )}
              </div>

              <div className="subpanel p-4">
                <div className="flex items-center justify-between gap-2">
                  <p className="text-xs uppercase tracking-[0.2em] text-stone-400">运行日志（最近 20 条）</p>
                  <button
                    type="button"
                    onClick={copyRecentLogs}
                    className="rounded-md border border-sky-300/35 bg-sky-400/10 px-2 py-1 text-[11px] text-sky-100 hover:bg-sky-400/20"
                  >
                    复制日志
                  </button>
                </div>
                <div className="scroll-pane mt-2 max-h-40 overflow-y-auto rounded-lg bg-black/35 p-2 text-xs text-stone-300">
                  {recentLogs.length === 0 ? (
                    <p className="px-2 py-1 text-stone-500">暂无日志</p>
                  ) : (
                    recentLogs.map((line, idx) => (
                      <p key={`${idx}-${line.slice(0, 12)}`} className="px-2 py-1 leading-5">
                        {line}
                      </p>
                    ))
                  )}
                </div>
              </div>
            </div>
          </aside>
        </section>

        <section id="section-timeline" className="panel mt-6 p-5 backdrop-blur-xl md:p-6">
          <div className="section-head section-head-sticky mb-5 flex flex-wrap items-center justify-between gap-3">
            <div>
              <p className="section-kicker">Timeline Feed</p>
              <h2 className="section-title mt-1 flex items-center gap-2">
                <span className="icon-badge">
                  <LineIcon name="timeline" />
                  <span className="icon-code">03</span>
                </span>
                区域三：监控信息流
              </h2>
            </div>
            <p className="text-sm text-stone-300">按时间轴展示巡检结果、视频回看、逐字稿和 Markdown 报告</p>
          </div>

          <div className="timeline-axis relative ml-2 pl-5">
            {timeline.length === 0 && (
              <div className="subpanel border-dashed p-6 text-sm text-stone-300">
                暂无巡检结果。启动监控并等待首批任务完成后，这里会自动刷新。
              </div>
            )}

            {timeline.map((item) => {
              const style = QUALITY_STYLE[item.conclusionKey] ?? QUALITY_STYLE.异常
              const expanded = Boolean(expandedMap[item.id])
              const transcriptText = item.transcript || '暂无逐字稿。'
              const lines = transcriptText.split('\n')
              const baseTitle = item.title || item.id
              const cardTitle = item.roomName && !String(baseTitle).includes(item.roomName) ? `${baseTitle}_${item.roomName}` : baseTitle
              const shortId = String(item.id || '--').slice(-8)
              return (
                <article key={item.id} className="group relative mb-6">
                  <span className={`timeline-node absolute -left-[29px] top-6 ${style.nodeTone}`} />

                  <div className={`timeline-card ${style.cardTone} rounded-2xl border-l-4 border ${style.cardBorder} bg-slate-900/65 p-4`}>
                    <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <p className="text-xs uppercase tracking-[0.18em] text-stone-400">{formatDateTime(item.time)}</p>
                        <h3 className="mt-1 text-lg font-semibold text-stone-100">{cardTitle}</h3>
                      </div>
                      <div className="flex items-center gap-2">
                        {style.alertLabel ? (
                          <span className="alert-flag">
                            <LineIcon name="alert" className="icon-inline" />
                            {style.alertLabel}
                          </span>
                        ) : null}
                        <span className={`rounded-full px-3 py-1 text-xs font-medium ${style.badge}`}>{style.label}</span>
                      </div>
                    </div>
                    <div className="meta-row mb-3">
                      <span className={`meta-chip ${style.metaTone}`}>{item.captureStatus || '抓流状态: 正常'}</span>
                      <span className="meta-chip">任务ID <span className="num-font">{shortId}</span></span>
                      <span className="meta-chip">逐字稿 <span className="num-font">{lines.length}</span> 行</span>
                      <span className="meta-chip">报告 <span className="num-font">{Math.max(0, (item.reportMarkdown || '').length)}</span> 字符</span>
                    </div>

                    <div className="grid gap-4 xl:grid-cols-[1.2fr_1fr] xl:items-stretch">
                      <div className="subpanel media-pane-glow p-3 xl:flex xl:h-full xl:flex-col">
                        <p className="mb-2 text-xs uppercase tracking-[0.18em] text-stone-400">录屏播放器</p>
                        <div className="mx-auto w-full max-w-[360px]">
                          <div
                            ref={(node) => {
                              videoFramePaneRefs.current[String(item.id)] = node
                            }}
                            className="video-frame aspect-[9/16] w-full"
                          >
                            <video
                              ref={(node) => {
                                videoRefs.current[item.id] = node
                              }}
                              src={item.videoUrl || undefined}
                              controls
                              muted
                              preload="metadata"
                              className="h-full w-full bg-black object-contain"
                            />
                          </div>
                        </div>
                      </div>

                      <div
                        className="report-surface report-shell flex min-h-0 flex-col overflow-hidden xl:h-full"
                        style={isXlViewport && pairedHeights[String(item.id)] ? { height: `${pairedHeights[String(item.id)]}px` } : undefined}
                      >
                        <div className="report-shell-head">AI 诊断报告（Markdown）</div>
                        <div className="report-shell-body markdown-body scroll-pane">
                          <ReactMarkdown>{item.reportMarkdown || '暂无报告内容。'}</ReactMarkdown>
                        </div>
                      </div>
                    </div>
                    <p className="muted-text mt-2 text-xs">
                      {item.videoUrl ? '9:16 画幅（1080x1920 比例），仅手动播放与暂停。' : '当前卡片无可用视频。'}
                    </p>
                    <div className="subpanel mt-3 p-3">
                      <button
                        type="button"
                        className="flex w-full items-center justify-between text-left"
                        onClick={() => toggleAccordion(item.id)}
                      >
                        <span className="text-sm font-medium text-stone-100">逐字稿（点击展开）</span>
                        <span className="text-xs text-sky-200">{expanded ? '收起 ▴' : '展开 ▾'}</span>
                      </button>

                      {expanded && (
                        <div className="scroll-pane mt-3 max-h-44 space-y-1 overflow-y-auto rounded-lg bg-black/35 p-2 text-xs leading-6 text-stone-200">
                          {lines.map((line, idx) => {
                            const match = line.match(TIMESTAMP_PATTERN)
                            if (!match) {
                              return (
                                <p key={`${item.id}-line-${idx}`} className="px-2">
                                  {line}
                                </p>
                              )
                            }
                            const minutes = Number(match[1])
                            const seconds = Number(match[2])
                            const totalSeconds = minutes * 60 + seconds
                            return (
                              <p key={`${item.id}-line-${idx}`} className="px-2">
                                <button
                                  type="button"
                                  onClick={() => jumpToTimestamp(item.id, totalSeconds)}
                                  className="timestamp-btn mr-2 px-1.5 py-0.5"
                                >
                                  [{match[1]}:{match[2]}]
                                </button>
                                <span>{match[3]}</span>
                              </p>
                            )
                          })}
                        </div>
                      )}
                    </div>
                  </div>
                </article>
              )
            })}
          </div>
        </section>
      </div>
    </div>
  )
}

export default App
