package com.example.sample;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class GreetingServiceTest {

    private final GreetingService service = new GreetingService();

    @Test
    void greetsByName() {
        assertEquals("Hello, Bob!", service.greet("Bob"));
    }

    @Test
    void greetsTheWorldWhenNameIsBlank() {
        assertEquals("Hello, world!", service.greet(" "));
    }

    @Test
    void greetsTheWorldWhenNameIsMissing() {
        assertEquals("Hello, world!", service.greet(null));
    }
}
