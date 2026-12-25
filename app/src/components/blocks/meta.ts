import {
  BookOpen,
  Dumbbell,
  Feather,
  GlassWater,
  HeartPulse,
  MoonStar,
  NotebookPen,
  PawPrint,
  ReceiptText,
  Scale,
  Sparkles,
  Utensils,
  type LucideIcon,
} from 'lucide-react'

interface KindVisual {
  label: string
  Icon: LucideIcon
}

/**
 * 仅用于展示的图标/中文名映射，不承载任何业务分支。
 * 未登记的种类一律走通用「日常记录」外观；后端可传 kindLabel 覆盖中文展示名。
 */
const KIND_VISUALS: Record<string, KindVisual> = {
  exercise: { label: '运动', Icon: Dumbbell },
  expense: { label: '支出', Icon: ReceiptText },
  sleep: { label: '睡眠', Icon: MoonStar },
  body: { label: '身体', Icon: HeartPulse },
  reading: { label: '阅读', Icon: BookOpen },
  water: { label: '饮水', Icon: GlassWater },
  pet_feeding: { label: '宠物喂食', Icon: PawPrint },
  food: { label: '饮食', Icon: Utensils },
  weight: { label: '体重', Icon: Scale },
  mood: { label: '心情', Icon: Sparkles },
  reflection: { label: '感想', Icon: Feather },
}

export function kindVisual(kind: string, kindLabel?: string): KindVisual {
  const found = KIND_VISUALS[kind.toLowerCase()]
  const label = kindLabel?.trim() || found?.label || '日常记录'
  return { label, Icon: found?.Icon ?? NotebookPen }
}

export const CHART_COLORS = [
  'var(--chart-1)',
  'var(--chart-2)',
  'var(--chart-3)',
  'var(--chart-4)',
  'var(--chart-5)',
  'var(--chart-6)',
  'var(--chart-7)',
  'var(--chart-8)',
]
