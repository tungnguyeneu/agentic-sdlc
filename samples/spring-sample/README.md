# spring-sample

The sample target repository for the agentic-sdlc platform (M3 onward). A small Spring Boot service with JUnit 5,
JaCoCo and Checkstyle. Its gates must pass on `main`.

```bash
./gradlew --no-daemon test jacocoTestReport checkstyleMain checkstyleTest
```

`GET /greeting?name=Ann` returns `Hello, Ann!`; without a name, `Hello, world!`.
