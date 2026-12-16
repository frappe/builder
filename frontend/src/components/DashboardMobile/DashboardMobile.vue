<template>
	<!-- each view declares its own header, which teleports into the shell -->
	<MobileShell>
		<slot />
		<template #nav>
			<DashboardMobileNav />
		</template>
	</MobileShell>
</template>
<script setup lang="ts">
import DashboardMobileNav from "@/components/DashboardMobile/DashboardMobileNav.vue";
import { MobileShell } from "frappe-ui";
</script>
