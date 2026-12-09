import { createBrowserRouter } from "react-router";
import { Alerts } from "@/routes/alerts";
import { Bundles } from "@/routes/bundles";
import { BundleDetail } from "@/routes/bundle-detail";
import { DeviceDetail } from "@/routes/device-detail";
import { Devices } from "@/routes/devices";
import { Events } from "@/routes/events";
import { Hosts } from "@/routes/hosts";
import { JobDetail } from "@/routes/job-detail";
import { Jobs } from "@/routes/jobs";
import { License } from "@/routes/license";
import { Login } from "@/routes/login";
import { NotFound } from "@/routes/not-found";
import { Overview } from "@/routes/overview";
import { Protected, Root } from "@/routes/root";
import { Schedules } from "@/routes/schedules";
import { SourceDetail } from "@/routes/source-detail";
import { Sources } from "@/routes/sources";
import { Storage } from "@/routes/storage";

// The server answers any page address with this app (see Dashboard in vahak/app.py), so a
// link to /jobs/<id> opens the right screen after a reload or when it is shared.
export const router = createBrowserRouter([
  {
    Component: Root,
    children: [
      { path: "login", Component: Login },
      {
        Component: Protected,
        children: [
          { index: true, Component: Overview },
          { path: "devices", Component: Devices },
          { path: "devices/:id", Component: DeviceDetail },
          { path: "sources", Component: Sources },
          { path: "sources/:id", Component: SourceDetail },
          { path: "bundles", Component: Bundles },
          { path: "bundles/:id", Component: BundleDetail },
          { path: "jobs", Component: Jobs },
          { path: "jobs/:id", Component: JobDetail },
          { path: "schedules", Component: Schedules },
          { path: "hosts", Component: Hosts },
          { path: "storage", Component: Storage },
          { path: "alerts", Component: Alerts },
          { path: "events", Component: Events },
          { path: "license", Component: License },
          { path: "*", Component: NotFound },
        ],
      },
    ],
  },
]);
