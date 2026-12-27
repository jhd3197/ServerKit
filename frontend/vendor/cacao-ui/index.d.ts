import type { HTMLAttributes, ReactElement, ReactNode } from 'react';
export function Badge(props: HTMLAttributes<HTMLSpanElement> & {
  dot?: boolean; dotClassName?: string;
}): ReactElement;
export function Stat(props: HTMLAttributes<HTMLDivElement> & {
  value: ReactNode; label?: ReactNode; unit?: ReactNode; delta?: ReactNode; caption?: ReactNode;
  slots?: { tag?: 'div' | 'span'; label?: string; value?: string; unit?: string;
    delta?: string; caption?: string; deltaProps?: HTMLAttributes<HTMLElement> & Record<string, unknown> };
}): ReactElement;
export function Meter(props: HTMLAttributes<HTMLDivElement> & {
  percent: number; header?: ReactNode; footer?: ReactNode; label?: string;
  semantics?: boolean; roundValue?: boolean; unbounded?: boolean;
  slots?: {track?: string; fill?: string | null; fillTag?: 'div' | 'span'};
}): ReactElement;
