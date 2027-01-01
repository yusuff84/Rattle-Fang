package main

import (
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"os"
	"time"

	"github.com/gofiber/fiber/v3"
)

const (
	connectionTimeout = 5 * time.Second
	shutdownTimeout   = 6 * time.Second
	maxHeaderBytes    = 8192
)

func run() error {
	if len(os.Args) != 1 {
		return errors.New("the benchmark fixture takes no arguments")
	}
	// Everything that is not set here keeps the default of Fiber, including its limit of 262,144 connections.
	app := fiber.New(fiber.Config{
		ReadTimeout:    connectionTimeout,
		WriteTimeout:   connectionTimeout,
		IdleTimeout:    connectionTimeout,
		ReadBufferSize: maxHeaderBytes,
	})
	jsonBody := []byte(`{"message":"Hello, World!"}`)
	app.Get("/plaintext", func(c fiber.Ctx) error {
		return c.SendString("Hello, World!")
	})
	app.Get("/json", func(c fiber.Ctx) error {
		c.Set(fiber.HeaderContentType, fiber.MIMEApplicationJSON)
		return c.Send(jsonBody)
	})
	// Go asks for the kernel limit as the listen backlog.
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return err
	}
	stopped := make(chan error, 1)
	go func() {
		// The supervisor closes stdin after all clients disconnect.
		var b [1]byte
		_, readErr := os.Stdin.Read(b[:])
		if errors.Is(readErr, io.EOF) {
			readErr = nil
		}
		stopped <- errors.Join(readErr, app.ShutdownWithTimeout(shutdownTimeout))
	}()
	fmt.Printf("READY %d\n", listener.Addr().(*net.TCPAddr).Port)
	// A custom listener never uses prefork, so this stays one process.
	if err := app.Listener(listener, fiber.ListenConfig{DisableStartupMessage: true}); err != nil {
		return err
	}
	return <-stopped
}

func main() {
	if err := run(); err != nil {
		log.Fatal(err)
	}
}
