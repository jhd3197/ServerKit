import { cn } from '@/lib/utils';

// Missing observations break the line instead of drawing a false zero.
export function Sparkline({ data = [], color = 'var(--accent-bright)', width = 120, height = 34, className }) {
    const observed = data.filter(Number.isFinite);
    if (!observed.length) return null;
    const max = Math.max(...observed);
    const min = Math.min(...observed);
    const span = max - min || 1;
    const pts = data
        .map((v, i) => {
            if (!Number.isFinite(v)) return '';
            const command = Number.isFinite(data[i - 1]) ? 'L' : 'M';
            const x = (i / (data.length - 1 || 1)) * width;
            const y = height - ((v - min) / span) * (height - 4) - 2;
            return `${command}${x},${y}`;
        })
        .join(' ');
    return (
        <svg className={cn('sk-spark', className)} width={width} height={height} aria-hidden="true">
            <path
                d={pts}
                fill="none"
                stroke={color}
                strokeWidth="1.6"
                strokeLinejoin="round"
                strokeLinecap="round"
            />
        </svg>
    );
}

export default Sparkline;
