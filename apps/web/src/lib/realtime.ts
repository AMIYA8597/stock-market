"use client";
import { createClient } from '@/lib/supabase/client';

import { getApiBaseUrl, getWsBaseUrl } from "@/lib/runtime-config";

export type ConnectionStatus = "connected" | "reconnecting" | "disconnected";

// The shape every backend WS route (app/websocket/router.py) actually sends:
// {"type": ..., "symbol": ..., "payload": {...}, "ts": ISO-8601, "source": ...}.
// Note the observation time field is `ts`, not `timestamp`.
export interface WsEnvelope {
  type: string;
  channel?: string;
  symbol?: string;
  payload?: Record<string, unknown>;
  ts?: string;
  source?: string;
}

export function isWsEnvelope(message: unknown): message is WsEnvelope {
  return (
    typeof message === "object" &&
    message !== null &&
    typeof (message as { type?: unknown }).type === "string"
  );
}

type MessageHandler = (message: unknown) => void;

class RealtimeManager {
  private ws: WebSocket | null = null;
  private status: ConnectionStatus = "disconnected";
  private statusSubscribers = new Set<(status: ConnectionStatus) => void>();
  private messageHandlers = new Set<MessageHandler>();
  
  private symbolRefs = new Map<string, number>();
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private reconnectDelay = 1000;
  private manuallyDisconnected = false;
  // connect() awaits a session and a ticket before it creates the socket, so
  // without this flag two overlapping calls (e.g. two components mounting)
  // both pass the readyState guard and open duplicate sockets.
  private connecting = false;

  public async connect() {
    this.manuallyDisconnected = false;
    if (this.connecting) {
      return;
    }
    if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    this.connecting = true;
    try {
      await this.openSocket();
    } finally {
      this.connecting = false;
    }
  }

  private async openSocket() {

    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }

    let token: string | undefined;
    try {
      const supabase = createClient();
      const { data: { session } } = await supabase.auth.getSession();
      token = session?.access_token;
    } catch {
      // ignore
    }

    if (!token) {
      // No session (public page, or not logged in yet) - there's nothing
      // to stream. Bail out instead of opening a WebSocket with an empty
      // ticket, which the backend correctly rejects with 403, which then
      // re-triggered this same reconnect loop forever - GlobalToast (and
      // therefore this connect()) mounts on every single page including
      // the public marketing/auth pages, so that loop flooded the console
      // everywhere, not just the dashboard.
      this.setStatus("disconnected");
      return;
    }

    let ticket = "";
    const ticketController = new AbortController();
    const ticketTimer = setTimeout(
      () => ticketController.abort(new Error("WebSocket ticket request timed out")),
      8_000,
    );
    try {
      const apiUrl = getApiBaseUrl();
      const res = await fetch(`${apiUrl}/api/v1/websocket_url/ticket`, {
        method: "POST",
        headers: { "Authorization": `Bearer ${token}` },
        signal: ticketController.signal,
      });
      if (res.ok) {
        const data = await res.json();
        ticket = data.ticket;
      }
    } catch {
      // ignore
    } finally {
      clearTimeout(ticketTimer);
    }

    if (!ticket) {
      // Have a session but couldn't mint a ticket (transient network/API
      // hiccup) - worth retrying with backoff, same as a dropped socket.
      this.setStatus("reconnecting");
      this.reconnectTimer = setTimeout(() => {
        this.reconnectDelay = Math.min(this.reconnectDelay * 2, 30000);
        this.connect();
      }, this.reconnectDelay + (Math.random() * 500));
      return;
    }

    this.setStatus("reconnecting");

    const cleanWsUrl = getWsBaseUrl();
    const base = cleanWsUrl.replace(/\/+$/, "");
    const wsBase = base.endsWith("/ws") ? base : `${base}/ws`;

    const wsUrl = `${wsBase}/stream?ticket=${encodeURIComponent(ticket)}`;

    // Handlers use their own `socket`, never `this.ws`: a stale socket's
    // events must not send on, or null out, a newer connection.
    const socket = new WebSocket(wsUrl);
    this.ws = socket;

    socket.onopen = () => {
      if (this.ws !== socket) {
        socket.close();
        return;
      }
      this.setStatus("connected");
      this.reconnectDelay = 1000;

      const activeSymbols = Array.from(this.symbolRefs.keys());
      if (activeSymbols.length > 0) {
        socket.send(JSON.stringify({ action: "subscribe", channel: "prices", symbols: activeSymbols }));
      }
    };

    socket.onmessage = (event) => {
      try {
        const message = JSON.parse(event.data as string);
        this.messageHandlers.forEach(handler => handler(message));
      } catch {
        // ignore
      }
    };

    socket.onclose = () => {
      if (this.ws !== socket) {
        return;
      }
      this.ws = null;
      if (this.manuallyDisconnected) {
        this.setStatus("disconnected");
        return;
      }
      this.setStatus("reconnecting");
      
      // Exponential backoff + jitter
      this.reconnectTimer = setTimeout(() => {
        // const jitter = Math.random() * 500;
        this.reconnectDelay = Math.min(this.reconnectDelay * 2, 30000);
        this.connect();
      }, this.reconnectDelay + (Math.random() * 500));
    };

    socket.onerror = () => {
      socket.close(); // triggers onclose
    };
  }

  public disconnect() {
    this.manuallyDisconnected = true;
    this.connecting = false;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.reconnectDelay = 1000;
    this.symbolRefs.clear();
    const socket = this.ws;
    this.ws = null;
    if (socket) {
      try {
        socket.onclose = null;
        socket.onerror = null;
        socket.onmessage = null;
        socket.close(1000, "logout");
      } catch {
        // ignore close errors
      }
    }
    this.setStatus("disconnected");
  }
  
  public subscribe(symbols: string[]) {
    let changed = false;
    const addedSymbols: string[] = [];
    
    for (const s of symbols) {
      if (!s) continue;
      const sym = s.toUpperCase();
      const count = this.symbolRefs.get(sym) || 0;
      this.symbolRefs.set(sym, count + 1);
      if (count === 0) {
        addedSymbols.push(sym);
        changed = true;
      }
    }
    
    if (changed && this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ action: "subscribe", channel: "prices", symbols: addedSymbols }));
    }
    
    if (this.symbolRefs.size > 0 && !this.ws) {
      this.connect();
    }
  }
  
  public unsubscribe(symbols: string[]) {
    let changed = false;
    const removedSymbols: string[] = [];
    
    for (const s of symbols) {
      if (!s) continue;
      const sym = s.toUpperCase();
      const count = this.symbolRefs.get(sym);
      if (count !== undefined) {
        if (count <= 1) {
          this.symbolRefs.delete(sym);
          removedSymbols.push(sym);
          changed = true;
        } else {
          this.symbolRefs.set(sym, count - 1);
        }
      }
    }
    
    if (changed && this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ action: "unsubscribe", channel: "prices", symbols: removedSymbols }));
    }
  }

  public onStatusChange(callback: (status: ConnectionStatus) => void) {
    this.statusSubscribers.add(callback);
    callback(this.status);
    return () => {
      this.statusSubscribers.delete(callback);
    };
  }
  
  public onMessage(callback: MessageHandler) {
    this.messageHandlers.add(callback);
    return () => {
      this.messageHandlers.delete(callback);
    };
  }
  
  public getStatus() {
    return this.status;
  }
  
  private setStatus(status: ConnectionStatus) {
    this.status = status;
    this.statusSubscribers.forEach(cb => cb(status));
  }
}

export const realtime = new RealtimeManager();
