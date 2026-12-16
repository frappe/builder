<template>
	<div class="flex h-screen">
		<DashboardSidebar />
		<slot />
	</div>
</template>
<script setup lang="ts">
import DashboardSidebar from "@/components/DashboardSidebar.vue";
</script>
