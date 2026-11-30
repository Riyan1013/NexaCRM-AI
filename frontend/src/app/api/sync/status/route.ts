import { NextResponse } from "next/server";
import { getSyncApiKey } from "@/lib/server/backend";

/** Tells the UI whether the server holds a sync key (the key itself is never returned). */
export async function GET() {
  return NextResponse.json({ configured: getSyncApiKey() !== null }, { headers: { "Cache-Control": "no-store" } });
}
