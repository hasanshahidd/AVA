// Help Desk area wrapper — width container only. Navigation lives in the global
// app sidebar's Help Desk submenu (components/layout/Sidebar.tsx), so no
// secondary nav bar here. ConfirmHost renders the in-app confirm box (_confirm.tsx).
import { ConfirmHost } from "./_confirm";
import { NavTrail } from "./_back"; // r10: detail pages' back links return to the page the user came from
import { HelpDeskGuard } from "./_access"; // r12: a page the role can't read says why

export default function HelpDeskLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="mx-auto w-full max-w-[1600px]"><HelpDeskGuard>{children}</HelpDeskGuard><ConfirmHost /><NavTrail /></div>
  );
}
