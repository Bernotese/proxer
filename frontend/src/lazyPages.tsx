import { lazy, type ComponentType } from 'react'
import { hasUnsavedChanges, reloadApp } from './router'

/**
 * Every page is a file of its own: the first visit loads the page that is open, the others follow when the browser
 * has nothing to do (loadAll), so a click never waits for one.
 */
const files = {
  Users: () => import('./pages/Users'),
  Account: () => import('./pages/Account'),
  Notifications: () => import('./pages/Notifications'),
  Dashboard: () => import('./pages/Dashboard'),
  ServiceDashboard: () => import('./pages/ServiceDashboard'),
  Documentation: () => import('./pages/Documentation'),
  Requirements: () => import('./pages/Requirements'),
  Apps: () => import('./pages/Apps'),
  AppForm: () => import('./pages/AppForm'),
  Sizing: () => import('./pages/Sizing'),
  VmList: () => import('./pages/VmList'),
  LabMap: () => import('./pages/LabMap'),
  Chat: () => import('./pages/Chat'),
  Energy: () => import('./pages/Energy'),
  EnergyDevices: () => import('./pages/EnergyDevices'),
  WhatRuns: () => import('./pages/WhatRuns'),
  VmEditor: () => import('./pages/VmEditor'),
  HostEditor: () => import('./pages/HostEditor'),
  CodeBrowser: () => import('./pages/CodeBrowser'),
  Jobs: () => import('./pages/Jobs'),
  History: () => import('./pages/HistoryPage'),
  Logs: () => import('./pages/Logs'),
  Settings: () => import('./pages/Settings'),
  ProxerUpdate: () => import('./pages/ProxerUpdate'),
  Service: () => import('./pages/Service'),
  Backups: () => import('./pages/Backups'),
  RestoreTests: () => import('./pages/RestoreTests'),
  Deletions: () => import('./pages/Deletions'),
  Drift: () => import('./pages/Drift'),
  Runs: () => import('./pages/Runs'),
  Storage: () => import('./pages/Storage'),
  Images: () => import('./pages/Images'),
  Integrations: () => import('./pages/Integrations'),
  IntegrationEditor: () => import('./pages/IntegrationEditor'),
  Modules: () => import('./pages/Modules'),
  ModuleEditor: () => import('./pages/ModuleEditor'),
  Checks: () => import('./pages/Checks'),
  Schedules: () => import('./pages/Schedules'),
  Updates: () => import('./pages/Updates'),
  Secrets: () => import('./pages/Secrets'),
  Variables: () => import('./pages/Variables'),
  Rollout: () => import('./pages/Rollout'),
  ImportVms: () => import('./pages/ImportVms'),
  Certificates: () => import('./pages/Certificates'),
  Subnets: () => import('./pages/Subnets'),
  Dns: () => import('./pages/Dns'),
  Proxy: () => import('./pages/Proxy'),
}

// the usual first page, already on its way while the login is checked
if (/^#?\/?$/.test(window.location.hash)) files.Dashboard().catch(() => {})

/** After an update of Proxer the old files are gone from the server: load the app again, once. */
const RELOADED = 'proxer-reloaded'
async function orReload<T>(load: () => Promise<T>): Promise<T> {
  try { return await load() } catch (e) {
    const before = Number(sessionStorage.getItem(RELOADED) ?? 0)
    if (Date.now() - before < 60_000 || hasUnsavedChanges()) throw e
    sessionStorage.setItem(RELOADED, String(Date.now()))
    reloadApp()
    return new Promise(() => {})
  }
}

function Missing() {
  return <div className="error" role="alert"><span className="grow">This page could not be loaded. Is Proxer running?</span><button onClick={() => reloadApp()}>Reload</button></div>
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- each page keeps its own props
function page<M, C extends ComponentType<any>>(load: () => Promise<M>, pick: (m: M) => C) {
  return lazy<C>(() => orReload(load).then((m) => ({ default: pick(m) }), () => ({ default: Missing as unknown as C })))
}

export const Users = page(files.Users, (m) => m.default)
export const Account = page(files.Account, (m) => m.default)
export const Notifications = page(files.Notifications, (m) => m.default)
export const Dashboard = page(files.Dashboard, (m) => m.default)
export const ServiceDashboard = page(files.ServiceDashboard, (m) => m.default)
export const Kiosk = page(files.ServiceDashboard, (m) => m.Kiosk)
export const SharedKiosk = page(files.ServiceDashboard, (m) => m.SharedKiosk)
export const Documentation = page(files.Documentation, (m) => m.default)
export const Requirements = page(files.Requirements, (m) => m.default)
export const Apps = page(files.Apps, (m) => m.default)
export const AppPage = page(files.Apps, (m) => m.AppPage)
export const AppForm = page(files.AppForm, (m) => m.default)
export const PickSet = page(files.AppForm, (m) => m.PickSet)
export const Sizing = page(files.Sizing, (m) => m.default)
export const VmList = page(files.VmList, (m) => m.default)
export const LabMap = page(files.LabMap, (m) => m.default)
export const WhatRuns = page(files.WhatRuns, (m) => m.default)
export const Chat = page(files.Chat, (m) => m.default)
export const Energy = page(files.Energy, (m) => m.default)
export const EnergyDevices = page(files.EnergyDevices, (m) => m.default)
export const VmEditor = page(files.VmEditor, (m) => m.default)
export const HostEditor = page(files.HostEditor, (m) => m.default)
export const CodeBrowser = page(files.CodeBrowser, (m) => m.default)
export const Jobs = page(files.Jobs, (m) => m.default)
export const History = page(files.History, (m) => m.default)
export const Logs = page(files.Logs, (m) => m.default)
export const SettingsPage = page(files.Settings, (m) => m.default)
export const ProxerUpdate = page(files.ProxerUpdate, (m) => m.default)
export const Service = page(files.Service, (m) => m.default)
export const Backups = page(files.Backups, (m) => m.default)
export const RestoreReport = page(files.RestoreTests, (m) => m.RestoreReport)
export const Deletions = page(files.Deletions, (m) => m.default)
export const DriftPage = page(files.Drift, (m) => m.default)
export const Runs = page(files.Runs, (m) => m.default)
export const Storage = page(files.Storage, (m) => m.default)
export const Images = page(files.Images, (m) => m.default)
export const Integrations = page(files.Integrations, (m) => m.default)
export const IntegrationEditor = page(files.IntegrationEditor, (m) => m.default)
export const Modules = page(files.Modules, (m) => m.default)
export const ModuleEditor = page(files.ModuleEditor, (m) => m.default)
export const Checks = page(files.Checks, (m) => m.default)
export const Schedules = page(files.Schedules, (m) => m.default)
export const Updates = page(files.Updates, (m) => m.default)
export const Secrets = page(files.Secrets, (m) => m.default)
export const Variables = page(files.Variables, (m) => m.default)
export const RolloutPage = page(files.Rollout, (m) => m.default)
export const ImportVms = page(files.ImportVms, (m) => m.default)
export const Certificates = page(files.Certificates, (m) => m.default)
export const Subnets = page(files.Subnets, (m) => m.default)
export const Dns = page(files.Dns, (m) => m.default)
export const Proxy = page(files.Proxy, (m) => m.default)

/** Loads all pages, a few at a time, once the open one is on the screen. */
export function loadAll() {
  const left = Object.values(files) as (() => Promise<unknown>)[]
  let timer = 0
  const next = () => {
    Promise.allSettled(left.splice(0, 6).map((f) => f())).then(() => { if (left.length) timer = window.setTimeout(next, 100) })
  }
  timer = window.setTimeout(next, 1200)
  return () => { left.length = 0; window.clearTimeout(timer) }
}
