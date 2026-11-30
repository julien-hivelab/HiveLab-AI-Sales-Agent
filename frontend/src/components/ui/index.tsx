import type { ReactNode, SelectHTMLAttributes } from "react";
import { cn } from "../../lib/utils";
import { Badge as ShadcnBadge, type BadgeProps } from "./badge";
import {
  DialogContent as ShadcnDialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "./dialog";
import { TabsList as ShadcnTabsList } from "./tabs";

export { Button } from "./button";
export { Card } from "./card";
export { Input } from "./input";
export { Textarea } from "./textarea";
export { Table } from "./table";
export { Tabs, TabsContent, TabsTrigger } from "./tabs";
export { Dialog, DialogTrigger } from "./dialog";

export function Badge(props: BadgeProps) {
  return <ShadcnBadge variant="secondary" {...props} />;
}

export function Select({ className, ...props }: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select className={cn("h-10 rounded-lg border border-border bg-background px-3 text-sm outline-none focus:ring-2 focus:ring-primary/30", className)} {...props} />;
}

export function TabsList({ className, ...props }: React.ComponentProps<typeof ShadcnTabsList>) {
  return <ShadcnTabsList className={cn("flex h-auto w-full justify-start gap-1 overflow-x-auto rounded-none border-b border-border bg-transparent p-2", className)} {...props} />;
}

export function DialogContent({ title, children }: { title: string; children: ReactNode }) {
  return <ShadcnDialogContent className="w-[min(94vw,480px)]">
    <DialogHeader><DialogTitle>{title}</DialogTitle><DialogDescription className="sr-only">Enregistrer une décision de revue commerciale.</DialogDescription></DialogHeader>
    {children}
  </ShadcnDialogContent>;
}
