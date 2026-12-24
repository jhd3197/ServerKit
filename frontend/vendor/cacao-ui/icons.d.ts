import type { ElementType, ReactElement, SVGProps } from 'react';
export function Icon(props: SVGProps<SVGSVGElement> & {
  name: string; icons: Readonly<Record<string, ElementType>>; fallback?: ElementType;
  label?: string; size?: number; weight?: string;
}): ReactElement | null;
