import { cn } from "@/lib/utils";

const palette = ["bg-indigo-100 text-indigo-700", "bg-emerald-100 text-emerald-700", "bg-sky-100 text-sky-700", "bg-amber-100 text-amber-700", "bg-rose-100 text-rose-700", "bg-violet-100 text-violet-700"];

function hash(s: string) {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
  return Math.abs(h);
}

export function Avatar({ text, seed, size = "md" }: { text: string; seed: string; size?: "sm" | "md" | "lg" }) {
  return (
    <span
      aria-hidden
      className={cn(
        "inline-flex shrink-0 items-center justify-center rounded-full font-heading font-semibold",
        palette[hash(seed) % palette.length],
        size === "sm" && "size-8 text-xs",
        size === "md" && "size-9 text-[13px]",
        size === "lg" && "size-16 text-xl",
      )}
    >
      {text}
    </span>
  );
}
