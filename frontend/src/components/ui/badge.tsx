import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "sig-badge",
  {
    variants: {
      variant: {
        default: "sig-badge-accent",
        secondary: "bg-secondary border-[color:var(--sig-line)] text-dim",
        destructive: "sig-badge-danger",
        success: "sig-badge-success",
        warning: "sig-badge-warning",
        outline: "",
        blue: "sig-badge-info",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  }
);

interface BadgeProps
  extends React.HTMLAttributes<HTMLDivElement>,
    VariantProps<typeof badgeVariants> {}

function Badge({ className, variant, ...props }: BadgeProps) {
  return <div className={cn(badgeVariants({ variant }), className)} {...props} />;
}

export { Badge, badgeVariants };
