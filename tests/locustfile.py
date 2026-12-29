"""Read-only browsing traffic for the team's own load balancer."""

import random

from locust import HttpUser, between, task


class Shopper(HttpUser):
    wait_time = between(0.5, 1.5)

    @task(3)
    def catalogue(self):
        with self.client.get("/api/products", catch_response=True) as result:
            if result.ok and not result.json():
                result.failure("Catalogue is empty")

    @task
    def category(self):
        response = self.client.get(
            "/api/products?category=Writing", name="/api/products?category"
        )
        if response.ok and response.json():
            item = random.choice(response.json())
            self.client.get(
                "/api/products/" + item["product_id"], name="/api/products/[id]"
            )
