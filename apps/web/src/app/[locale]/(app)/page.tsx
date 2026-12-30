import { redirect } from "@/i18n/navigation";

export default function RootPage({
  params,
}: {
  params: { locale: string };
}) {
  redirect({ href: "/dashboard", locale: params.locale });
}
