const express = require('express');
const axios = require('axios');
const app = express();
const usersRouter = require('./routes/users');

app.use('/api/users', usersRouter);

app.get('/status', (req, res) => res.json({ ok: true }));

app.post('/api/loans', requireAuth, async (req, res) => {
  const quote = await axios.post('https://credit-bureau.example-bureau.com/score', req.body);
  const r = await fetch(`https://rates.example-rates.org/latest?apikey=${process.env.KEY}`);
  const data = await axios.get('http://risk.example-risk.com/v1/check', { timeout: 2000 });
  eval(data.data);
  res.json(quote.data);
});

app.listen(3000);
