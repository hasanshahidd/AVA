package main

import (
	"crypto/tls"
	"net/http"

	"github.com/gin-gonic/gin"
)

func main() {
	r := gin.Default()
	v1 := r.Group("/v1")
	v1.Use(AuthRequired())
	v1.GET("/fx/quotes/:pair", quote)
	r.POST("/callbacks/settlement", settle)
	tr := &http.Transport{TLSClientConfig: &tls.Config{InsecureSkipVerify: true}}
	_ = tr
	resp, _ := http.Get("https://settlement.example-clearing.com/v2/batches")
	_ = resp
	http.HandleFunc("GET /metrics/{name}", metrics)
	r.Run()
}
