import { useTranslation } from 'react-i18next'
import { useDisplayLocale } from '@/hooks/use-display-locale'
import { usePrivacyMode } from '@/hooks/use-privacy-mode'
import { formatCurrency } from '@/lib/format'

/** Shared spending-versus-budget bar for Overview and Budgets.
 *
 * `percentage` is what has been spent so far. `projectedPercentage`, when the
 * caller knows it, is where the month is heading: the bar draws that remainder
 * in a lighter shade, so "spent 40%, heading for 130%" reads in one glance
 * rather than two numbers to compare by hand.
 */
export function BudgetSpendingProgress({ percentage, projectedPercentage, budgetAmount, currency, categoryName, showBudgetLabel = true }: {
  percentage: number
  projectedPercentage?: number
  budgetAmount: number
  currency: string
  categoryName: string
  showBudgetLabel?: boolean
}) {
  const { t } = useTranslation()
  const locale = useDisplayLocale()
  const { mask } = usePrivacyMode()
  // The colour answers "is this row in trouble", so the projection counts even
  // when what has actually been spent is still inside the limit.
  const worst = Math.max(percentage, projectedPercentage ?? 0)
  const barColor = worst > 100 ? 'bg-rose-500' : worst >= 80 ? 'bg-amber-400' : 'bg-emerald-500'
  const filled = Math.min(Math.max(percentage, 0), 100)
  const ahead = projectedPercentage == null ? filled : Math.min(Math.max(projectedPercentage, 0), 100)

  return (
    <div className="flex items-center gap-2">
      <div
        role="progressbar"
        aria-label={`${t('dashboard.spendingByCategory')}: ${categoryName}`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={filled}
        aria-valuetext={mask(`${Math.round(percentage)}%`)}
        className="relative flex-1 h-1.5 bg-muted/60 rounded-full overflow-hidden"
      >
        {ahead > filled && (
          <div
            aria-hidden
            className={`absolute inset-y-0 rounded-full opacity-40 ${barColor}`}
            style={{ left: `${filled}%`, width: `${ahead - filled}%` }}
          />
        )}
        <div
          className={`relative h-full rounded-full transition-all ${barColor}`}
          style={{ width: `${filled}%` }}
        />
      </div>
      {showBudgetLabel && <span className={`text-[11px] tabular-nums font-medium shrink-0 ${worst > 100 ? 'text-rose-500' : worst >= 80 ? 'text-amber-500' : 'text-muted-foreground'}`}>
        {mask(t('dashboard.ofBudget', { budget: formatCurrency(budgetAmount, currency, locale) }))}
      </span>}
    </div>
  )
}
