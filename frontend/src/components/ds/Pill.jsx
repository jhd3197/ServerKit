import { Badge } from '@cacao/ui';
import { cn } from '@/lib/utils';

// Status pill: a small dot + label. Replaces ad-hoc per-page status badges.
// kind: 'green' | 'amber' | 'red' | 'cyan' | 'violet' | 'gray'
export function Pill({ kind = 'gray', dot = true, className, children, ...props }) {
    return (
        <Badge dot={dot} dotClassName="sk-pill__dot" className={cn('sk-pill', `sk-pill--${kind}`, className)} {...props}>
            {children}
        </Badge>
    );
}

export default Pill;
